#!/usr/bin/env python3
"""task 079: the D3D ownership layer src/gpu_own.c (docs/modules/gpu.md) on the real build.
Every flavour: gown_end re-arms D3D for exactly the classes asked (dev+8 deferred bits; SetRenderTarget(dev+0x40C, dev+0x410)
+ the viewport saved at begin), gown_report never arms / pushes inside a D3D draw, the clr_fix rect clamp and its asm glue, the
mode-switch end (generations + re-arm), the index-cache generation flush (stock until the GPU passed the bump, then re-recorded).
TELEM builds (telem / study / ptagent): the CHECK region scan (report inside BEGIN, bad report offset, bad JUMP, wrap, clear rect
outside the clip, surface left other than D3D's, unbalanced BEGIN), the frame scan's attribution through the region ring, and the
PGRAPH error-path hook at 0x18A630 (snapshot before D3D clears INTR).   usage: emu_gown.py build.xbe build.map"""
import sys, struct, os, random
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
import re as _re
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
TEL = 'OCC_gown_chk' in S
print('flavour:', 'TELEM (CHECK mode compiled in)' if TEL else 'release-like (no CHECK)')
fails = []
def check(name, ok, info=''):
    print('  %-86s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
GDEV = 0x18F800
def gd(o): return E.r32(GDEV + o)
def gw(o, v): E.w32(GDEV + o, v)
def f2u(f): return struct.unpack('<I', struct.pack('<f', f))[0]
def ret(): return E.mu.reg_read(UC_X86_REG_EAX)
GO_SURF, GO_DEFER = 1, 2
calls = []
E.stubs[0x1812C0] = ('SetRT', 2, lambda a: calls.append(('rt', a[0], a[1])) or 0)
E.stubs[0x1817F0] = ('SetVP', 1, lambda a: calls.append(('vp', tuple(E.r32(a[0] + 4 * i) for i in range(6)))) or 0)
E.stubs[0x1830A0] = ('Clear', 6, lambda a: calls.append(('clear', a, [E.r32(a[1] + 4 * i) for i in range(4 * a[0])] if a[1] else [])) or 0)
vis = []
E.stubs[0x181080] = ('VisEntry', 1, lambda a: vis.append(a[0]) or (0x80060000 + 16 * (a[0] & 0xFF)))

# ---- gown_begin / gown_end: dirtying
RT, Z = GDEV + 0x2150, GDEV + 0x219C
gw(0x40C, RT); gw(0x410, Z); gw(0xC, 0x12); gw(8, 0)
vp0 = (8, 16, 640, 360, 0, f2u(1.0))
for i, v in enumerate(vp0): gw(0xB00 + 4 * i, v)
E.call(S['OCC_gown_begin'], args=(2,))
for i, v in enumerate((0, 0, 1280, 720, 0, f2u(1.0))): gw(0xB00 + 4 * i, v)     # the region's own SetRenderTarget reset it
calls.clear(); E.call(S['OCC_gown_end'], args=(2, 0))
check('gown_end(classes 0): no D3D call, dev+8 untouched', calls == [] and gd(8) == 0 and E.r32(S['OCC_gown_cur']) == 0)
E.call(S['OCC_gown_begin'], args=(2,)); calls.clear(); E.call(S['OCC_gown_end'], args=(2, GO_DEFER))
check('gown_end(GO_DEFER): dev+8 |= 0x47F (every deferred class of D3D_FlushDirtyState 0x187330), no push', gd(8) == 0x47F and calls == [], hex(gd(8)))
gw(8, 0)
for i, v in enumerate(vp0): gw(0xB00 + 4 * i, v)
E.call(S['OCC_gown_begin'], args=(2,))
for i, v in enumerate((0, 0, 1280, 720, 0, f2u(1.0))): gw(0xB00 + 4 * i, v)
calls.clear(); E.call(S['OCC_gown_end'], args=(2, GO_SURF))
check('gown_end(GO_SURF): SetRenderTarget(dev+0x40C, dev+0x410) then SetViewport(the viewport saved at begin)',
      calls == [('rt', RT, Z), ('vp', vp0)] and gd(8) == 0, str(calls))
n0 = E.r32(S['OCC_gown_ck'] + 0)
E.call(S['OCC_gown_begin'], args=(3,)); E.call(S['OCC_gown_begin'], args=(4,)); E.call(S['OCC_gown_end'], args=(4, 0))
check('nested gown_begin counted (gown_ck[GOK_NEST])', E.r32(S['OCC_gown_ck']) == n0 + 1)

# ---- gown_report: rule R1
r0 = E.r32(S['OCC_gown_ck'] + 9 * 4)
gw(0xC, 0x812); vis.clear(); E.call(S['OCC_gown_report'], args=(0x605,)); e_in = ret()
gw(0xC, 0x012); E.call(S['OCC_gown_report'], args=(0x605,)); e_out = ret()
check('gown_report inside a D3D draw (dev+0xC 0x800): 0, the entry is not armed, refused +1; outside: the entry',
      e_in == 0 and e_out == 0x80060050 and vis == [0x605] and E.r32(S['OCC_gown_ck'] + 9 * 4) == r0 + 1)

# ---- gpu_mark (49_gpu_markers.asm, cheap marker): refused inside a D3D draw, its mask bit cleared
PBUF = 0x80F20000
E.stubs[0x188660] = ('StartPush', 1, lambda a: PBUF)
ms_cur = []                                                      # gown_cur at each MakeSpace (085 follow-up: gown_stamp's region)
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: ms_cur.append(E.r32(S['OCC_gown_cur'])) or gd(0))   # 085 follow-up: gown_stamp pushes through gpu_push.c
PBUF0 = 0x80F21000
gw(0, PBUF0); vis.clear(); ms_cur.clear(); E.call(S['OCC_gown_stamp'], args=(0x606, 6)); e_st = ret()
check('085 gown_stamp outside any region: the entry + GET_REPORT type 1 (2 dwords at Put) inside region 6, gown_cur 0 after',
      e_st == 0x80060060 and vis == [0x606] and E.r32(PBUF0) == 0x000417D0 and E.r32(PBUF0 + 4) == 0x01060060 and gd(0) == PBUF0 + 8
      and E.r32(S['OCC_gown_cur']) == 0 and ms_cur == [6], '%x %s %x %s' % (e_st, vis, gd(0), ms_cur))
gw(0xC, 0x812); r2 = E.r32(S['OCC_gown_ck'] + 9 * 4); p2 = gd(0); E.call(S['OCC_gown_stamp'], args=(0x606, 6))
check('085 gown_stamp inside a D3D draw: 0, no push, refused +1', ret() == 0 and gd(0) == p2 and E.r32(S['OCC_gown_ck'] + 9 * 4) == r2 + 1)
gw(0xC, 0x012)
E.mu.mem_write(S['g_gmark'], b'\x01'); E.mu.mem_write(S['g_gm_cheap'], b'\x01'); E.w32(S['g_gm_sel'], 0); E.w32(S['g_gm_set'], 0)
E.w32(S['g_gm_mask'], 0); r1 = E.r32(S['OCC_gown_ck'] + 9 * 4)
gw(0, PBUF); E.w32(PBUF, 0); gw(0xC, 0x812); vis.clear(); E.call(S['gpu_mark'], eax=1)
m_in = E.r32(S['g_gm_mask']); v_in = list(vis)
gw(0xC, 0x012); E.call(S['gpu_mark'], eax=1)
check('gpu_mark inside a D3D draw: no entry armed, no push, mask bit clear, refused +1; outside: GET_REPORT pushed',
      v_in == [] and m_in & 2 == 0 and E.r32(S['OCC_gown_ck'] + 9 * 4) == r1 + 1 and vis == [0x401] and E.r32(PBUF) == 0x000417D0
      and E.r32(S['g_gm_mask']) & 2 == 2, '%x %s' % (m_in, vis))
E.mu.mem_write(S['g_gmark'], b'\x00')
# ---- rect clamp (bound target's logical size: the FRONT buffer's size when the RT is the back buffer)
for at, data, fmt in ((RT, 0x03000000, 0x11212), (GDEV + 0x2168, 0x03400000, 0x11212), (Z, 0x04000000, 0x12E2A)):
    E.w32(at + 4, data); E.w32(at + 0xC, fmt); E.w32(at + 0x10, 0x4F2CF4FF)
gw(0x500, f2u(1)); gw(0x504, f2u(1)); E.w32(0x18F598, 0)
RC = 0x80F00000
rects = [(-5, -5, 100, 100), (1200, 700, 1400, 800), (1300, 0, 1400, 10), (50, 60, 50, 70)]
for i, r in enumerate(rects):
    for j, v in enumerate(r): E.w32(RC + 16 * i + 4 * j, v)
E.call(S['OCC_gown_clamp_rects'], args=(RC, 4)); n = ret()
out = [tuple(struct.unpack('<4i', E.mem(RC + 16 * i, 16))) for i in range(n)]
check('gown_clamp_rects: clamped to 1280x720 (front buffer size for the back buffer), empty rects dropped',
      n == 2 and out == [(0, 0, 100, 100), (1200, 700, 1280, 720)], str(out))

# ---- clr_fix (41_clear.asm -> gown_clrfix): no culler buffer -> the full colour clear, counted
E.w32(S['OCC_occ_valid'], 0)
E.mu.mem_write(S['g_clr_pend'], b'\x01'); E.w32(S['g_clr_color'], 0x00123456); f0 = E.r32(S['g_clr_fixn'])
calls.clear(); E.call(S['clr_fix'])
cl = [c for c in calls if c[0] == 'clear']
check('clr_fix: one D3D Clear(1, bounded rect, TARGET 0xF0, colour, 1.0, 0) as a region, g_clr_fixn +1, pending cleared',
      len(cl) == 1 and tuple(cl[0][1][2:]) == (0xF0, 0x123456, 0x3F800000, 0) and cl[0][1][0] == 1 and cl[0][2] == [0, 0, 1280, 720] and E.r32(S['g_clr_fixn']) == f0 + 1
      and E.mem(S['g_clr_pend'], 1) == b'\x00', str(calls))
calls.clear(); E.call(S['clr_fix'])
check('clr_fix with nothing pending: no Clear', calls == [])

# ---- mode-switch end: generations + re-arm
g0 = [E.r32(S['OCC_gown_gen'] + 4 * k) for k in range(4)]
gw(8, 0); calls.clear()
E.call(S['OCC_gown_res_begin']); E.w32(0x18F598, E.r32(0x18F598) ^ 0x1022); E.call(S['OCC_gown_res_end'], args=(1,))
g1 = [E.r32(S['OCC_gown_gen'] + 4 * k) for k in range(4)]
check('res_switch end (reset, MS type changed): SURF / AA / RES generations +1, CAP same; dev+8 re-armed; RT re-sent, viewport left full',
      [b - a for a, b in zip(g0, g1)] == [1, 1, 1, 0] and gd(8) == 0x47F and calls == [('rt', RT, Z)], str(calls))
calls.clear(); E.call(S['OCC_gown_res_end'], args=(0,))
g2 = [E.r32(S['OCC_gown_gen'] + 4 * k) for k in range(4)]
check('res_switch end (Halo side only, no begin): RES +1 only, no SetRenderTarget', [b - a for a, b in zip(g1, g2)] == [0, 0, 1, 0] and calls == [])
check('res_switch calls the layer (gown_res_begin after the idle wait, gown_res_end before BC_SWITCH_END)',
      any(S.get('OCC_gown_res_begin') == E.r32(a + 1) + a + 5 for a in range(S['res_switch'], S['res_switch'] + 0x400) if E.mem(a, 1) == b'\xe8')
      and any(S.get('OCC_gown_res_end') == (E.r32(a + 1) + a + 5) & 0xffffffff for a in range(S['res_switch'], S['res_switch'] + 0x400) if E.mem(a, 1) == b'\xe8'))

# ---- index-cache generation flush (harness as emu_pbc.py)
DEV, PB, POOL, USER, PFIFO = 0x80C00000, 0x80C10000, 0x80E00000, 0x80BF0000, 0x80BE0000
RING_END = PB + 0x40000
E.w32(0x192390, DEV); E.mu.mem_write(DEV, bytes(0x2400)); E.w32(DEV + 4, RING_END)
E.w32(DEV + 0x10, PB); E.w32(DEV + 0x14, RING_END); E.w32(DEV + 0x2304, USER); E.w32(DEV + 0x404, PFIFO)
def set_get(va): E.w32(USER + 0x44, va & 0x0FFFFFFF)
E.stubs[0x1873A0] = ('PrepareForDraw', 1, None)
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: E.r32(DEV))
E.stubs[0x188230] = ('fence', 1, None)
E.w32(S['OCC_pbj_k'], 4); E.w32(S['OCC_pbj_tint'], 0)
E.w32(S['OCC_pbc_pool'], POOL); E.w32(S['OCC_pbc_pool_sz'], 0x100000)
E.w32(0x1D66A0, EMU_STUB + 0xF500); _heap = [0x80D00000]
def _alloc(a):
    r = _heap[0]; _heap[0] += 0x40000; return r
E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, _alloc)
E.w32(S['OCC_pbc_on'], 4)
IDX = 0x80800000; pos = [PB + 0x100]
def draw(idx, a):
    E.mu.mem_write(a, struct.pack('<%dH' % len(idx), *idx))
    st = pos[0]; E.w32(DEV, st); E.call(0x1842D0, args=(5, len(idx), a))
    sp = E.r32(DEV); pos[0] = sp + 0x40; return st, sp
random.seed(79); idx = [random.randrange(65536) for _ in range(500)]
set_get(PB)
s1, e1 = draw(idx, IDX); set_get(e1); s2, e2 = draw(idx, IDX)
check('index cache before the bump: recorded, then replayed (BEGIN / JUMP / END = 5 dwords)', (e2 - s2) // 4 == 5 and E.r32(S['OCC_pbj_nc']) == 1)
set_get(s2)                                                  # GPU still before the last use
fl0 = E.r32(S['OCC_pbj_flushes'])
E.call(S['OCC_gown_bump'], args=(1 << 0,))
check('gown_bump(SURF): flush requested (pbj_flush_req)', E.r32(S['OCC_pbj_flush_req']) == 1)
s3, e3 = draw(idx, IDX)
check('GPU not past the bump: draws stock (no JUMP, index copy in the ring), copies kept',
      (e3 - s3) // 4 > 5 and E.r32(S['OCC_pbj_flush_req']) == 1 and E.r32(S['OCC_pbj_flushes']) == fl0)
set_get(e3)
u0 = E.r32(S['OCC_pbc_used']); s4, e4 = draw(idx, IDX)
check('GPU past the bump: pool + table reset, the stream recorded again and replayed',
      E.r32(S['OCC_pbj_flush_req']) == 0 and E.r32(S['OCC_pbj_flushes']) == fl0 + 1 and (e4 - s4) // 4 == 5 and E.r32(S['OCC_pbj_nc']) == 1
      and E.r32(S['OCC_pbc_used']) <= u0)
cap0 = E.r32(S['OCC_gown_gen'] + 12); E.call(S['OCC_gown_bump'], args=(1 << 3,))
check('gown_bump(CAP): capture generation +1, no index-cache flush', E.r32(S['OCC_gown_gen'] + 12) == cap0 + 1 and E.r32(S['OCC_pbj_flush_req']) == 0)
# ---- task 085 (b): what a recorded copy may hold (record-time audit, every flavour) and (c) coverage counters
check('085 index cache: every copy recorded so far passed the record-time audit (pbj_segbad 0)', E.r32(S['OCC_pbj_segbad']) == 0)
SB = 0x80F40000
def seg(ws):
    for i_, x in enumerate(ws): E.w32(SB + 4 * i_, x)
    E.call(S['OCC_pbj_seg_ok'], args=(SB, SB + 4 * len(ws))); return ret()
okw = [0x40001800 | (3 << 18), 1, 2, 3, 0x00041808, 9, 0x00020000]
bad = {'GET_REPORT': [0x40001800 | (1 << 18), 1, 0x000417D0, 0x01060070, 0x00020000],
       'SURFACE (0x20C)': [0x000C020C, 0, 0, 0, 0x00020000], 'CLEAR_SURFACE': [0x00041D94, 0xF0, 0x00020000],
       'BEGIN': [0x000417FC, 5, 0x00020000], 'incrementing 0x1800': [0x00041800, 1, 0x00020000],
       'two ARRAY_ELEMENT32': [0x00041808, 1, 0x00041808, 2, 0x00020000], 'no end JUMP': [0x40001800 | (1 << 18), 1, 0x00040110]}
res_ = {k: seg(v) for k, v in bad.items()}
check('085 pbj_seg_ok: index data + end JUMP accepted; a report / surface / clear / BEGIN / other method, a second ARRAY_ELEMENT32 or a missing end JUMP refused',
      seg(okw) == 1 and not any(res_.values()), str(res_))
cv0 = [E.r32(S['OCC_pbj_cov'] + 4 * k) for k in range(4)]
s5, e5 = draw(idx, IDX)                                          # (a hit: the stream above, GPU past its copies)
set_get(e5)
short = [1, 2, 3]; s6, e6 = draw(short, IDX + 0x20000)           # (below pbc_min: fresh)
cv1 = [E.r32(S['OCC_pbj_cov'] + 4 * k) for k in range(4)]
d_ = [b - a for a, b in zip(cv0, cv1)]
check('085 coverage pbj_cov: draws +2, replayed +1, indices +503, replayed indices +500 (a replay + a fresh short draw)',
      d_ == [2, 1, 503, 500] and (e5 - s5) // 4 == 5, str(d_))

if TEL:
    # ---- CHECK mode: region scan
    GB = 0x80A00000; GL = GB + 0x10000
    E.mu.mem_write(GB, bytes(0x12000))
    gw(0x10, GB); gw(0x14, GL); gw(0x48C, 0x80060000)
    for k in range(1, 16): gw(0x48C + 4 * k, 0)
    E.w32(S['OCC_gown_chk'], 1)
    def first(): return [E.r32(S['OCC_gown_first'] + 4 * i) for i in range(8)]
    def reset_first(): E.mu.mem_write(S['OCC_gown_first'], bytes(32))
    def ck(k): return E.r32(S['OCC_gown_ck'] + 4 * k)
    cur = [GB + 0x100]
    def region(rid, words, at=None):
        p0 = at if at is not None else cur[0]
        gw(0, p0); gw(0xC, 0x12); E.call(S['OCC_gown_begin'], args=(rid,))
        p = p0
        for w in words:
            if w == 'WRAP': E.w32(p, (GB & 0x0FFFFFFF) | 1); p = GB; continue
            E.w32(p, w); p += 4
        gw(0, p); E.call(S['OCC_gown_end'], args=(rid, 0)); cur[0] = p + 0x40
        return p0, p
    reset_first()
    region(5, [0x000417FC, 5, 0x000417D0, 0x01060070, 0x000417FC, 0])
    check('CHECK: GET_REPORT inside an open BEGIN -> GOK_INBEGIN, first = {kind 2, region 5, 0x17D0, data}',
          ck(2) == 1 and first()[:4] == [2, 5, 0x17D0, 0x01060070], str([hex(x) for x in first()]))
    b0 = ck(3); region(6, [0x000417FC, 5, 0x00041800, 0x00010002])
    check('CHECK: region left a BEGIN open -> GOK_BEGIN', ck(3) == b0 + 1)
    r5 = ck(5); region(7, [0x000417D0, 0x01060070, 0x000417D0, 0x01123450, 0x000417D0, 0x02060080])
    check('CHECK: GET_REPORT outside D3D\'s report pages / type != 1 -> GOK_REPORT x2 (the in-page one passes)', ck(5) == r5 + 2)
    j0 = ck(4); region(8, [0x00040110, 0, (0x00345000) | 1, 0x00040110, 0])
    check('CHECK: JUMP that is neither D3D\'s wrap nor an index-cache replay -> GOK_JUMP', ck(4) == j0 + 1)
    # task 085 (a): replays are followed into the copy (index data only, entered inside BEGIN, end JUMP back to the END word)
    CP = POOL + 0xF0000
    def copy_at(cp, ret, extra=()):
        ws = [0x40001800 | (2 << 18), 0x00020001, 0x00040003] + list(extra) + [0x00041808, 5, (ret & 0x0FFFFFFF) | 1]
        for i_, x in enumerate(ws): E.w32(cp + 4 * i_, x)
    copy_at(CP, GB + 20)                                         # region below: after the wrap, END at GB + 20
    j1 = ck(4); w0 = ck(12); rp0 = ck(16); rn0 = ck(17)
    region(8, [0x00040110, 0, 'WRAP', 0x00040110, 0, 0x000417FC, 5, (CP & 0x0FFFFFFF) | 1, 0x000417FC, 0], at=GL - 0x20)
    check('CHECK: D3D\'s wrap JUMP followed and a replay JUMP into the index-cache pool followed into the copy: index data, '
          'end JUMP back to the END word -> no violation, no truncation, GOK_REPLAYS +1',
          ck(4) == j1 and ck(12) == w0 and ck(16) == rp0 and ck(17) == rn0 + 1, str([ck(k) for k in (4, 12, 16, 17)]))
    def rep_case(ret, extra=(), begin=True, later=None):
        p0 = cur[0]; jp = p0 + (8 if begin else 0)
        copy_at(CP, ret(jp) if callable(ret) else ret, extra)
        ws = ([0x000417FC, 5] if begin else []) + [(CP & 0x0FFFFFFF) | 1] + ([0x000417FC, 0] if begin else [])
        if later: ws += later(jp)
        reset_first(); r0 = ck(16); region(11, ws, at=p0)
        return ck(16) - r0, [E.r32(S['OCC_gown_first'] + 4 * i) for i in range(8)]
    n_, f_ = rep_case(lambda jp: jp + 0x40)
    check('CHECK replay: end JUMP returning elsewhere than the resume address -> GOK_REPLAY (x 2: value = return, expected = resume)',
          n_ == 1 and f_[0] == 16 and f_[1] == 11 and f_[4] != 0, str([hex(x) for x in f_]))
    n_, f_ = rep_case(lambda jp: jp + 4, extra=(0x00041D94, 0xF0))
    check('CHECK replay: a CLEAR_SURFACE word inside a copy -> GOK_REPLAY (x 1, value = the word)', n_ == 1 and f_[3] == 0x00041D94 and f_[4] == 1, str([hex(x) for x in f_]))
    n_, f_ = rep_case(lambda jp: jp + 4, begin=False)
    check('CHECK replay: a replay JUMP outside an open BEGIN -> GOK_REPLAY (x 0)', n_ == 1 and f_[4] == 0, str([hex(x) for x in f_]))
    # a later use of the same copy re-patched its end JUMP (legal once the GPU passed the first use): accepted
    n_, f_ = rep_case(lambda jp: jp + 24, later=lambda jp: [0x000417FC, 5, (CP & 0x0FFFFFFF) | 1, 0x000417FC, 0])
    check('CHECK replay: end JUMP pointing at a LATER use of the same copy (re-patched after the GPU passed) -> accepted for both uses',
          n_ == 0, str([hex(x) for x in f_]))
    c0 = ck(6); region(9, [0x00080200, (1280 << 16), (720 << 16), 0x00081D98, (1300 << 16) | 0, (10 << 16) | 0, 0x00041D94, 0xF0])
    c1 = ck(6); region(9, [0x00080200, (1280 << 16), (720 << 16), 0x00081D98, (1279 << 16) | 0, (719 << 16) | 0, 0x00041D94, 0xF0])
    check('CHECK: CLEAR_SURFACE with a rect past the surface clip -> GOK_CLEAR; a rect inside passes', c1 == c0 + 1 and ck(6) == c1)
    E.w32(RT + 4, 0x03000000); E.w32(Z + 4, 0x04000000)
    s0 = ck(7); region(10, [0x000C020C, 0x14001400, 0x03100000, 0x04000000])
    s1_ = ck(7); region(10, [0x000C020C, 0x14001400, 0x03000000, 0x04000000])
    check('CHECK: a region left COLOR_OFFSET != D3D\'s RT descriptor -> GOK_SURF; D3D\'s values pass', s1_ == s0 + 1 and ck(7) == s1_)
    # ---- frame scan attribution (mode 2)
    reset_first(); E.w32(S['OCC_gown_chk'], 2)
    fstart = cur[0]; gw(0, fstart); E.call(S['OCC_gown_frame'])
    E.w32(fstart, 0x00040110); E.w32(fstart + 4, 0)
    E.w32(S['OCC_gown_chk'], 1)
    a0, a1 = region(9, [0x00040110, 0, 0x000417FC, 5, 0x00041D94, 0xF0, 0x000417FC, 0], at=fstart + 8)
    reset_first(); E.w32(S['OCC_gown_chk'], 2)
    gw(0, a1); E.call(S['OCC_gown_frame'])
    f = first()
    check('CHECK frame scan (mode 2): the violation is attributed to the region whose words hold it (region ring)',
          f[0] == 2 and f[1] == 9 and f[2] == 0x1D94, str([hex(x) for x in f]))
    cvf0 = [E.r32(S['OCC_pbj_cov'] + 4 * k) for k in range(4)]; E.call(S['OCC_gown_frame'])
    E.w32(S['OCC_pbj_cov'], E.r32(S['OCC_pbj_cov']) + 7); E.w32(S['OCC_pbj_cov'] + 12, E.r32(S['OCC_pbj_cov'] + 12) + 300); E.call(S['OCC_gown_frame'])
    check('085 coverage (telem): gown_cov = the last frame\'s pbj_cov deltas (draws, replayed, indices, replayed indices)',
          [E.r32(S['OCC_gown_cov'] + 4 * k) for k in range(4)] == [7, 0, 0, 300])
    E.w32(S['OCC_gown_chk'], 0)
    # ---- index-cache race check
    E.w32(S['OCC_gown_chk'], 1); rc0 = ck(8); gw(0x2304, USER)   # (on the console [0x192390] IS 0x18F800)
    set_get(PB); pos[0] = PB + 0x8000
    idx2 = [random.randrange(65536) for _ in range(300)]
    sa, ea = draw(idx2, IDX + 0x10000); set_get(ea); sb, eb = draw(idx2, IDX + 0x10000)
    cva = (E.r32(sb + 8) & ~3) | 0x80000000
    E.w32(S['OCC_pbj_tint'], 0x7FFFFFFF); E.w32(S['OCC_pbj_plast'], 0xFFFFFFF)   # stale bookkeeping says 'free'
    set_get(cva + 8)                                         # but the GPU is inside that copy
    sc, ec = draw(idx2, IDX + 0x10000)
    check('CHECK: index-cache copy the GPU is inside is not re-patched (GOK_PBJRACE), another copy / stock used',
          ck(8) == rc0 + 1 and (E.r32(sc + 8) & ~3) | 0x80000000 != cva)
    E.w32(S['OCC_gown_chk'], 0); E.w32(S['OCC_pbj_tint'], 0)
    # ---- PGRAPH error path hook
    b = E.mem(0x18A630, 5)
    check('0x18A630 (D3D PGRAPH error path) -> JMP gown_dpc_stub', b[0] == 0xE9 and 0x18A635 + struct.unpack('<i', b[1:])[0] == S['gown_dpc_stub'])
    E.mu.mem_map(0xFD000000, 0x402000)
    NV = 0xFD000000
    for o, v in ((0x400100, 0x00100000), (0x400108, 0x00000002), (0x400704, 0x00000100), (0x400708, 0x0000031C), (0x40070C, 0x03438000),
                 (0x40014C, 0x97), (0x400710, 0x11), (0x3244, (fstart + 8) & 0x0FFFFFFF), (0x3240, 0x00C10200)):
        E.w32(NV + o, v)
    E.mu.mem_write(S['OCC_gown_dpc'], bytes(96))
    E.mu.mem_write(S['OCC_gown_fatal'], bytes(96))
    PNV = 0x80F10000; E.w32(PNV, NV)
    sp = 0x50E000; E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_ECX, PNV)
    E.mu.reg_write(UC_X86_REG_EBX, 0x1111); E.mu.reg_write(UC_X86_REG_EBP, 0x2222)
    E.mu.emu_start(S['gown_dpc_stub'], 0x18A635, count=100000)
    d = [E.r32(S['OCC_gown_dpc'] + 4 * i) for i in range(24)]
    esp = E.mu.reg_read(UC_X86_REG_ESP)
    check('DPC stub: snapshot = valid, INTR, NSOURCE, TRAPPED_ADDR / DATA lo / hi, CTX_SWITCH1, DMA_GET; region at DMA_GET',
          d[0] == 0x4F574E47 and d[1:6] == [0x00100000, 2, 0x100, 0x31C, 0x03438000] and d[6] == 0x97 and d[12] == (fstart + 8) & 0x0FFFFFFF
          and d[20] == 9 and d[23] == 1, str([hex(x) for x in d]))
    check('DPC stub: then the displaced sub esp, 8 / push ebx / push ebp, ECX kept, at 0x18A635',
          esp == sp - 16 and E.r32(esp) == 0x2222 and E.r32(esp + 4) == 0x1111 and E.mu.reg_read(UC_X86_REG_ECX) == PNV
          and E.mu.reg_read(UC_X86_REG_EIP) == 0x18A635)
    check('handled 0x100 / 0x31C kept only as first event', E.r32(S['OCC_gown_fatal']) == 0)
    first = E.mem(S['OCC_gown_dpc'], 92)
    for source, addr in ((0, 0x17D0), (0x42, 0x17D0), (2, 0x100)):
        E.w32(NV + 0x400108, source); E.w32(NV + 0x400704, addr)
        E.call(S['OCC_gown_dpc_hook'], args=(PNV,))
    check('zero NSOURCE / handled bit 0x40 / method 0x100 excluded', E.r32(S['OCC_gown_fatal']) == 0)
    E.w32(NV + 0x400108, 0x10); E.w32(NV + 0x400704, 0x1017D0); E.w32(NV + 0x400708, 0xDEAD1234)
    E.call(S['OCC_gown_dpc_hook'], args=(PNV,))
    f = [E.r32(S['OCC_gown_fatal'] + 4 * i) for i in range(24)]
    ring = E.mem(S['OCC_gown_fatal_ring'], 512)
    check('terminal event after handled mailbox captured independently with GET, frame and history',
          f[0:5] == [0x4F574E47, 0x100000, 0x10, 0x1017D0, 0xDEAD1234] and f[12] == d[12]
          and f[18:20] == [E.r32(S['OCC_gown_ri']), E.r32(S['OCC_gown_ck'] + 13 * 4)]
          and ring == E.mem(S['OCC_gown_ring'], 512) and E.mem(S['OCC_gown_dpc'], 92) == first and f[23] == 1)
    E.w32(NV + 0x400704, 0xBC8); E.w32(NV + 0x400708, 0xCAFE)
    E.call(S['OCC_gown_dpc_hook'], args=(PNV,))
    check('latest candidate replaces previous candidate, first event remains separate',
          E.r32(S['OCC_gown_fatal'] + 12) == 0xBC8 and E.r32(S['OCC_gown_fatal'] + 16) == 0xCAFE
          and E.r32(S['OCC_gown_fatal'] + 92) == 2 and E.mem(S['OCC_gown_dpc'], 92) == first)
    E.w32(NV + 0x400108, 0x40); E.w32(NV + 0x400704, 0x100)
    E.call(S['OCC_gown_dpc_hook'], args=(PNV,))
    check('later handled event cannot replace fatal candidate', E.r32(S['OCC_gown_fatal'] + 12) == 0xBC8)
    E.w32(NV + 0x400100, 0x1000)                             # a context switch only: no snapshot, no count
    E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_ECX, PNV)    # (D3D's fastcall ECX; the earlier E.call()s leave whatever the hook's code did to it)
    E.mu.emu_start(S['gown_dpc_stub'], 0x18A635, count=100000)
    check('DPC stub: INTR without ERROR / NOTIFY -> nothing recorded', E.r32(S['OCC_gown_dpc'] + 23 * 4) == 7)
else:
    check('release-like build: 0x18A630 stock (no PGRAPH hook), no CHECK symbols',
          E.mem(0x18A630, 5) == bytes([0x83, 0xEC, 0x08, 0x53, 0x55]) and 'gown_dpc_stub' not in S)

# ======================================================================================================================
# task 085: the paths ported onto the layer (design doc section 4). Every flavour: each D3D call of the path runs inside its
# region (gown_cur = its id), regions never nest (GOK_NEST unchanged), the end re-arms the classes asked (GO_COPY = dev+8 |=
# 0x47F for D3D's AA-copy protocol sites), gown_cur is 0 after. TELEM: the ring entry = region | classes << 16 over the
# path's words, the region scan of those words is clean (D3D-like quads / surface packets), and the new checks (GOK_RT on a
# GO_KEEPRT region that did not hand back the RT, GOK_TEX after the switch's unbind, GOK_INBEGIN for FLIP_STALL / WAIT_FOR_IDLE).
print('---- task 085: ported paths')
from unicorn.x86_const import UC_X86_REG_ESP as _ESP
GOR = dict(GOCC=9, PASS=10, RESOLVE=16, HYUP=17, HYDIR=18, HYRT=19, SCPOST=20, SHOT=21, SKY=22, RES=1)
GO_RS_, GO_REPORT_, GO_PB_, GO_PS_, GO_VS_, GO_TEX_, GO_KEEPRT_ = 4, 8, 0x10, 0x20, 0x40, 0x80, 0x100
GO_COPY_ = GO_DEFER | GO_RS_ | GO_PS_ | GO_VS_ | GO_TEX_
ev = []                                                          # ('b', region) / ('e', region, classes) at the C entries
E.mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: ev.append(('b', E.r32(uc.reg_read(_ESP) + 4))), begin=S['OCC_gown_begin'], end=S['OCC_gown_begin'])
E.mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: ev.append(('e', E.r32(uc.reg_read(_ESP) + 4), E.r32(uc.reg_read(_ESP) + 8))), begin=S['OCC_gown_end'], end=S['OCC_gown_end'])
def gcur(): return E.r32(S['OCC_gown_cur'])
d3d = []                                                         # (name, gown_cur at the call)
RB = 0x80A80000; RL = RB + 0x40000
E.mu.mem_write(RB, bytes(0x42000))
gw(0x10, RB); gw(0x14, RL); gw(0, RB + 0x100); gw(0xC, 0x12); gw(8, 0); gw(0x470, 0); gw(0x474, 0)
gw(0x48C, 0x80060000)
for k in range(1, 16): gw(0x48C + 4 * k, 0)
HRT, HZ = GDEV + 0x2150, GDEV + 0x219C                           # Halo's target: the back buffer + depth (descriptors' Data below)
E.w32(HRT + 4, 0x03000000); E.w32(HZ + 4, 0x04000000); E.w32(GDEV + 0x2168 + 4, 0x03400000); E.w32(GDEV + 0x2180 + 4, 0x03800000)
gw(0x40C, HRT); gw(0x410, HZ)
for k in range(4): gw(0xBA0 + 4 * k, 0)
def emit(ws):
    p = gd(0)
    for x in ws: E.w32(p, x); p += 4
    gw(0, p)
def surf_words(rt, z): return [0x000C020C, 0x14001400, E.r32(rt + 4) if rt else 0, E.r32(z + 4) if z else 0]
def st(addr, name, n, fn=None):
    def f(a):
        d3d.append((name, gcur()))
        return fn(a) if fn else 0
    E.stubs[addr] = (name, n, f)
RESTORE_RT = [True]
saved = {}
def _save(a): saved['rt'] = gd(0x40C); saved['z'] = gd(0x410)
def _setup(a): emit(surf_words(a[1], 0)); gw(0x40C, a[1]); gw(0x410, 0)      # D3D's copy setup: SetRenderTarget(dst, no Z)
def _restore(a):
    if RESTORE_RT[0]: gw(0x40C, saved['rt']); gw(0x410, saved['z']); emit(surf_words(saved['rt'], saved['z']))
def _quad(a):                                                    # D3D's AA quad 0x185100: BEGIN / inline vertices / END = 0x26 dwords
    p = a[0]
    ws = [0x000417FC, 8, 0x40000000 | (0x21 << 18) | 0x1818] + [0] * 0x21 + [0x000417FC, 0]
    for i, x in enumerate(ws): E.w32(p + 4 * i, x)
    return p + 4 * len(ws)
def _setrt(a):
    calls.append(('rt', a[0], a[1])); gw(0x40C, a[0]); gw(0x410, a[1]); emit(surf_words(a[0], a[1]))
st(0x184E50, 'save', 1, _save); st(0x184D80, 'setup', 4, _setup); st(0x188660, 'startpush', 1, lambda a: gd(0))
st(0x185100, 'quad', 4, _quad); st(0x184FE0, 'restore', 1, _restore); st(0x182800, 'settss', 3); st(0x187330, 'flush', 0)
st(0x1812C0, 'setrt', 2, _setrt); st(0x181950, 'settex', 2, lambda a: gw(0xBA0 + 4 * a[0], a[1]))
def ck_(k): return E.r32(S['OCC_gown_ck'] + 4 * k)
def nviol(): return E.r32(S['OCC_gown_first'] + 7 * 4) if TEL else 0
def ring_last():
    i = (E.r32(S['OCC_gown_ri']) - 1) & 31
    return [E.r32(S['OCC_gown_ring'] + 16 * i + 4 * j) for j in range(4)]
if TEL: E.w32(S['OCC_gown_chk'], 1)
def path(name, fn, region, cls, names=None, expect_ev=None):
    """run fn (a call into the build); every D3D call of the path inside `region`, one begin / end pair, classes cls"""
    d3d.clear(); ev.clear(); gw(8, 0); n0 = ck_(0); v0 = nviol(); s0 = ck_(10) if TEL else 0; p0 = gd(0)
    fn()
    inside = all(c == region for _, c in d3d) and len(d3d) > 0
    evs = ev if expect_ev is None else expect_ev
    pair = ev == (evs if expect_ev is not None else [('b', region), ('e', region, cls)])
    rearm = (gd(8) & 0x47F == 0x47F) == bool(cls & GO_DEFER)
    ok = inside and pair and rearm and gcur() == 0 and ck_(0) == n0 and (names is None or [n for n, _ in d3d] == names)
    info = '%s ev=%s d3d=%s dev8=%x' % (name, ev, d3d, gd(8))
    if TEL:
        rl = ring_last()
        ok = ok and nviol() == v0 and (expect_ev is not None or (rl[0] == region | cls << 16 and rl[1] == p0 and rl[2] == gd(0) and ck_(10) == s0 + (p0 != gd(0))))
        info += ' ring=%s viol+%d' % ([hex(x) for x in rl], nviol() - v0)
    check('085 %s: D3D calls inside region %d, one region, classes 0x%x (dev+8 %s), no nesting%s' % (name, region, cls, 're-armed' if cls & GO_DEFER else 'untouched',
          '; ring entry + clean region scan' if TEL else ''), ok, '' if ok else info)
    return ok
COPY = ['save', 'setup', 'startpush', 'quad', 'restore']
# ---- msaa_resolve (34_msaa_resolve.asm)
E.w32(S['g_pp'] + 0x10, 0x1022); E.w32(S['g_res_W'], 1280); E.w32(S['g_res_H'], 720); E.w32(S['g_res_cur'], 0)
E.w32(S['g_resolve_push'], 0)
path('msaa_resolve', lambda: E.call(S['msaa_resolve']), GOR['RESOLVE'], GO_COPY_ | GO_KEEPRT_, ['save', 'setup', 'settss', 'settss', 'flush', 'startpush', 'quad', 'restore', 'settss'])
check('085 msaa_resolve: the render target handed back (RT / Z = Halo\'s)', gd(0x40C) == HRT and gd(0x410) == HZ)
# ---- hy_upscale (35_hybrid_480w.asm): two passes in one region, then the RT hand-back (hy_rtt_end) as its own region
HYS = S['g_hy_surf']
for i, v in enumerate((0x00040001, 0x03C00000, 0, 0x00011229, (79 << 24) | (719 << 12) | 1279, 0)): E.w32(HYS + 4 * i, v)
E.w32(S['g_res_W'], 854); E.w32(S['g_res_H'], 480); E.w32(S['g_res_physW'], 1280); E.w32(S['g_res_physH'], 720)
E.w32(S['g_resolve_va'], 0); E.w32(S['g_hy_va'], 0x83C00000); E.w32(S['g_pp'] + 0x10, 0x0011)
E.mu.mem_write(S['g_rtt_on'], b'\x00'); E.mu.mem_write(S['g_hy_exp'], b'\x00'); E.w32(S['g_aa1x_va'], 0)
path('hy_upscale', lambda: E.call(S['hy_upscale']), GOR['HYUP'], GO_COPY_ | GO_KEEPRT_, COPY + COPY)
# ---- hy_rtt_present: render-to-temp frame: pass 2 (HYUP), then hy_rtt_end's SetRenderTarget (HYRT); never nested
E.mu.mem_write(S['g_rtt_on'], b'\x01'); E.w32(S['g_rtt_size'], E.r32(HYS + 0x10)); E.w32(S['g_rtt_halo_bb'], E.r32(0x2E35A4)); E.w32(S['g_rtt_alias_desc'], 0)
d3d.clear(); ev.clear(); n0 = ck_(0)
E.call(S['hy_rtt_present'])
check('085 hy_rtt_present: pass 2 in GOR_HYUP, then hy_rtt_end\'s SetRenderTarget(bb, Z) in GOR_HYRT (two regions, no nesting)',
      ev == [('b', 17), ('e', 17, GO_COPY_ | GO_KEEPRT_), ('b', 19), ('e', 19, 0)] and [d for d in d3d] == [(n, 17) for n in COPY] + [('setrt', 19)]
      and ck_(0) == n0 and gcur() == 0 and gd(0x40C) == HRT, str((ev, d3d)))
# ---- hy_direct (staged without HUD redirect: the copy only, RT handed back) and full (RT left at the next front)
gw(0x214C, 2); E.w32(S['g_pp'] + 0x10, 0x1022); E.mu.mem_write(S['g_hy_direct'], b'\x01')
path('hy_direct (copy only)', lambda: E.call(S['hy_direct']), GOR['HYDIR'], GO_COPY_ | GO_PB_ | GO_KEEPRT_, COPY)
E.mu.mem_write(S['g_hy_direct'], b'\x05'); E.w32(GDEV + 0x2168, 0x00040001)
path('hy_direct (copy + HUD into the front)', lambda: E.call(S['hy_direct']), GOR['HYDIR'], GO_COPY_ | GO_PB_, COPY + ['setrt'])
check('085 hy_direct: RT = the next front, no Z (D3D\'s descriptors: consistent with what was pushed)', gd(0x40C) == GDEV + 0x2168 and gd(0x410) == 0)
path('hy_direct_end', lambda: E.call(S['hy_direct_end']), GOR['HYRT'], 0, ['setrt'])
check('085 hy_direct_end: RT back to the back buffer + depth', gd(0x40C) == HRT and gd(0x410) == HZ)
E.mu.mem_write(S['g_hy_direct'], b'\x00')
# ---- aa1x_begin / aa1x_present: RT hand-overs
path('aa1x_begin', lambda: E.call(S['aa1x_begin']), GOR['HYRT'], 0, ['setrt'])
path('aa1x_present', lambda: E.call(S['aa1x_present']), GOR['HYRT'], 0, ['setrt'])
# ---- shot_gpu_copy (60_debug_tools.asm)
E.stubs[S['fb_pool_alloc']] = ('fb_pool_alloc', 5, lambda a: 0x83000000)
idle_at = []
E.stubs[S['gpu_idle']] = ('gpu_idle', 0, lambda a: idle_at.append(gcur()) or 0)
E.w32(S['g_shot_w'], 1280); E.w32(S['g_shot_h'], 720); E.w32(S['g_shot_surf'], GDEV + 0x2168)
path('shot_gpu_copy', lambda: E.call(S['shot_gpu_copy']), GOR['SHOT'], GO_COPY_ | GO_KEEPRT_, COPY)
check('085 shot_gpu_copy: the GPU-idle wait (CPU reads the copy) after the region', idle_at == [0], str(idle_at))
# ---- sky_probe (46_sky.asm)
st(0x064070, 'flare_state', 1); st(0x181C00, 'begin_vis', 0); st(0x1846C0, 'begin_prim', 1); st(0x184580, 'vtx4f', 5)
def _endprim(a): emit([0x000417FC, 7, 0x000417FC, 0])
def _endvis(a): emit([0x000417CC, 0, 0x000417D0, 0x01060000 | (16 * (a[0] & 0xFF) & 0xFFF)])
st(0x184700, 'end_prim', 0, _endprim); st(0x181C30, 'end_vis', 1, _endvis)
E.mu.mem_write(S['g_popts_eff'], bytes([E.mem(S['g_popts_eff'], 1)[0] | 4])); E.w32(S['OCC_occ_valid'], 0)
E.mu.mem_write(0x2FEB88, b'\x00\x00'); E.mu.mem_write(0x2FC6C0, b'\x00\x00'); E.mu.mem_write(0x2FC6EC, b'\x00'); E.mu.mem_write(0x2FEDC9, b'\x01')
E.mu.mem_write(S['g_sky_wait'], b'\x00'); E.mu.mem_write(0x2FC6F4, struct.pack('<4h', 0, 0, 720, 1280))
path('sky_probe', lambda: E.call(S['sky_probe']), GOR['SKY'], GO_RS_ | GO_VS_ | GO_REPORT_ | GO_KEEPRT_, None)
check('085 sky_probe: Halo\'s flare state + per tile Begin / 4 vertices / End + a visibility test, all inside GOR_SKY',
      d3d[0][0] == 'flare_state' and sum(1 for n, _ in d3d if n == 'end_vis') == sum(1 for n, _ in d3d if n == 'begin_prim') >= 1
      and sum(1 for n, _ in d3d if n == 'vtx4f') == 4 * sum(1 for n, _ in d3d if n == 'end_prim') and all(c == 22 for _, c in d3d), str(d3d[:8]))
# ---- gpu_mark: the cheap marker's report entry through gown_report (raw reports only through the layer)
gm = S['gpu_mark']
check('085 gpu_mark: the cheap marker calls OCC_gown_stamp (region GOR_MARK; no direct D3D_VIS_ENTRY 0x181080)',
      any(E.mem(a, 1) == b'\xe8' and (a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]) & 0xffffffff == S['OCC_gown_stamp'] for a in range(gm, gm + 0x200))
      and not any(E.mem(a, 1) == b'\xe8' and (a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]) & 0xffffffff == 0x181080 for a in range(gm, gm + 0x200)))
# ---- gown_stamp (gpu_mark's cheap marker, gspan_mark): its own region outside any region, none inside an open one (no nesting)
E.stubs[0x188680] = ('MakeSpace', 2, lambda a: ms_cur.append(gcur()) or gd(0))   # (the pbj section re-stubbed it)
E.mu.mem_write(S['g_gmark'], b'\x01'); E.mu.mem_write(S['g_gm_cheap'], b'\x01'); E.w32(S['g_gm_mask'], 0); E.mu.mem_write(S['g_gm_kick'], b'\x00')
ev.clear(); ms_cur.clear(); n0 = ck_(0); p0 = gd(0); E.call(S['gpu_mark'], eax=1)
check('085 gpu_mark (cheap): GET_REPORT inside its own region GOR_MARK 5, gown_cur 0 after, no nesting',
      ev[:1] == [('b', 5)] and ms_cur == [5] and E.r32(p0) == 0x000417D0 and gd(0) == p0 + 8 and gcur() == 0 and ck_(0) == n0, str((ev, ms_cur)))
E.mu.mem_write(S['g_gmark'], b'\x00')
ev.clear(); ms_cur.clear(); p0 = gd(0); E.call(S['OCC_gspan_begin'], args=(12,))
check('085 gspan_begin outside a region: GET_REPORT inside its own region GOR_SPAN 6, gown_cur 0 after',
      ev[:1] == [('b', 6)] and ms_cur == [6] and gd(0) == p0 + 8 and gcur() == 0, str((ev, ms_cur)))
E.call(S['OCC_gown_begin'], args=(4,)); ev.clear(); ms_cur.clear(); p0 = gd(0); E.call(S['OCC_gspan_end'], args=(12,))
inner = list(ev); cur_in = gcur(); E.call(S['OCC_gown_end'], args=(4, 0))
check('085 gspan_end inside SEAM: pushed inside SEAM (no SPAN region, gown_cur stays 4, no nesting)',
      inner == [] and ms_cur == [4] and cur_in == 4 and gd(0) == p0 + 8 and ck_(0) == n0, str((inner, ms_cur)))
if TEL:
    # ---- HW sw85b GOK_RT: seam_post pauses SEAM for sc_post (which binds its own target sc_dst) and resumes SEAM for gpu_ctx_restore
    HOLD, SCDST = 0x200, 0x80F32000
    E.w32(SCDST + 4, 0x03E00000)
    def seam_seq(hold, restore):
        gw(0x40C, HRT); gw(0x410, HZ); E.w32(S['OCC_gown_first'] + 28, 0); r = ck_(15)
        E.call(S['OCC_gown_begin'], args=(4,)); E.call(S['OCC_gown_end'], args=(4, GO_RS_ | GO_PS_ | GO_VS_ | GO_TEX_ | hold))
        E.call(S['OCC_gown_begin'], args=(20,)); gw(0x40C, SCDST); gw(0x410, 0); emit(surf_words(SCDST, 0))
        E.call(S['OCC_gown_end'], args=(20, GO_RS_ | GO_REPORT_ | GO_PS_ | GO_VS_ | GO_TEX_))
        E.call(S['OCC_gown_begin'], args=(4,))
        if restore: gw(0x40C, HRT); gw(0x410, HZ); emit(surf_words(HRT, HZ))
        E.call(S['OCC_gown_end'], args=(4, GO_RS_ | GO_PS_ | GO_VS_ | GO_TEX_ | GO_KEEPRT_))
        return ck_(15) - r, [E.r32(S['OCC_gown_first'] + 4 * i) for i in range(5)]
    d_old, f_old = seam_seq(0, True)
    check('085 CHECK sw85b repro: SEAM / SCPOST (sc_dst) / SEAM without GO_HOLD -> GOK_RT {15, 4, bb, depth, sc_dst} (the false positive)',
          d_old == 1 and f_old == [15, 4, HRT, HZ, SCDST], str([hex(x) for x in f_old]))
    d_new, _ = seam_seq(HOLD, True)
    check('085 CHECK GO_HOLD: the resumed SEAM judges KEEPRT against the paused one\'s RT / Z: restore to bb + depth -> no GOK_RT', d_new == 0)
    d_bad, f_bad = seam_seq(HOLD, False)
    check('085 CHECK GO_HOLD: a resumed SEAM that does NOT hand back bb + depth -> GOK_RT (expected = bb)', d_bad == 1 and f_bad[4] == HRT, str([hex(x) for x in f_bad]))
    gw(0x40C, HRT); gw(0x410, HZ)
# ---- the mode switch's texture unbind (census first: what can be bound at Present)
E.w32(0x2E359C, 0x80F31000)                                     # Halo's screen alias 0 (a render-target texture header)
for k, t in enumerate((0, 0x80F31000, 0x80F30000, 0)): gw(0xBA0 + 4 * k, t)
E.w32(0x80F30004, 0x03000000)                                    # stage 2: a header over the back buffer's memory
u0 = E.r32(S['OCC_gown_unbound']); d3d.clear(); calls.clear()
E.call(S['OCC_gown_res_begin']); during = [gd(0xBA0 + 4 * k) for k in range(4)]
E.call(S['OCC_gown_res_end'], args=(1,))
check('085 mode switch: gown_res_begin unbinds every bound stage through D3D SetTexture(s, NULL) (stages 1 and 2 here), counted',
      [(n) for n, _ in d3d if n == 'settex'] == ['settex', 'settex'] and during == [0, 0, 0, 0] and E.r32(S['OCC_gown_unbound']) == u0 + 2, str(d3d))
if TEL:
    cen = [E.r32(S['OCC_gown_tcen'] + 4 * k) for k in range(4)]
    check('085 census (telem): none / Halo render-target texture / frame-buffer memory / other counted; last pointers kept',
          cen[0] >= 2 and cen[1] >= 1 and cen[2] >= 1 and E.r32(S['OCC_gown_tlast'] + 8) == 0x80F30000, str(cen))
sw = S['res_switch']
idl = S['res_gpu_idle']
calls_to = lambda t: [a for a in range(sw, sw + 0x500) if E.mem(a, 1) == b'\xe8' and (a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]) & 0xffffffff == t]
check('085 res_switch: GPU idle + gown_res_begin on the reset path AND on the Halo-side-only path (2 x each, idle first)',
      len(calls_to(idl)) == 2 and len(calls_to(S['OCC_gown_res_begin'])) == 2 and all(a < b for a, b in zip(calls_to(idl), calls_to(S['OCC_gown_res_begin']))))
# ---- sc_post (seam.c): its own region inside SEAM's bracket (static: seam_post calls gown_begin with 20 between the SEAM ones)
if 'OCC_seam_post' in S:
    sp_ = S['OCC_seam_post']; nxt = min(v for v in S.values() if v > sp_ and v < sp_ + 0x10000)
    seq = []
    for a in range(sp_, min(nxt, sp_ + 0x8000)):
        if E.mem(a, 1) == b'\xe8' and (a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]) & 0xffffffff in (S['OCC_gown_begin'], S['OCC_gown_end']):
            pre = E.mem(a - 8, 8); m = _re.search(rb'\x6a(.)$', pre) or _re.search(rb'\xc7\x04\x24(.)\x00\x00\x00$', pre)
            seq.append(('b' if (a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]) & 0xffffffff == S['OCC_gown_begin'] else 'e', m.group(1)[0] if m else None))
    bs = [x for k_, x in seq if k_ == 'b']
    check('085 seam_post: regions SEAM (4), SC_POST (20), SEAM (4) begun in that order (sc_post split out of SEAM)', bs[:3] == [4, 20, 4] or bs == [4, 20, 4], str(seq))
if TEL:
    # ---- new CHECK rules on ported paths
    RESTORE_RT[0] = False                                        # a D3D restore that did NOT hand back the render target
    E.w32(S['g_resolve_push'], 0); E.w32(S['g_pp'] + 0x10, 0x1022); E.w32(S['g_res_W'], 1280); E.w32(S['g_res_H'], 720)
    gw(0x40C, HRT); gw(0x410, HZ); r0_ = ck_(15); E.mu.mem_write(S['OCC_gown_first'], bytes(32))
    E.call(S['msaa_resolve'])
    f = [E.r32(S['OCC_gown_first'] + 4 * i) for i in range(8)]
    check('085 CHECK: a GO_KEEPRT region (msaa_resolve) that leaves another RT -> GOK_RT, first = {15, region 16, rt, z, expected}',
          ck_(15) == r0_ + 1 and f[0] == 15 and f[1] == 16 and f[4] == HRT, str([hex(x) for x in f]))
    RESTORE_RT[0] = True; gw(0x40C, HRT); gw(0x410, HZ)
    E.call(S['OCC_gown_res_begin']); t0_ = ck_(14); gw(0xBA0 + 4, 0x80F31000); E.call(S['OCC_gown_res_end'], args=(0,))
    check('085 CHECK: a stage bound again before the switch ends -> GOK_TEX', ck_(14) == t0_ + 1)
    gw(0xBA0 + 4, 0)
    E.w32(S['OCC_gown_fbold'], 0x02C00000); E.w32(0x80F30004, 0x02C00000); gw(0xBA0, 0x80F30000)
    t1_ = ck_(14); E.call(S['OCC_gown_begin'], args=(16,)); E.call(S['OCC_gown_end'], args=(16, 0))
    check('085 CHECK: at a region begin, a stage bound to a frame buffer the last reset freed -> GOK_TEX', ck_(14) == t1_ + 1)
    gw(0xBA0, 0)
    i0_ = ck_(2); gw(0, RB + 0x30000); E.call(S['OCC_gown_begin'], args=(18,))
    emit([0x000417FC, 7, 0x00040130, 0, 0x00040110, 0, 0x000417FC, 0]); E.call(S['OCC_gown_end'], args=(18, 0))
    check('085 CHECK: FLIP_STALL / WAIT_FOR_IDLE inside an open BEGIN -> GOK_INBEGIN x2', ck_(2) == i0_ + 2)
    E.w32(S['OCC_gown_chk'], 0)
    # ---- telem-only ported paths: gpu_pass (gpu_pass.c), gocc (gocc.c: both GPU passes), seam.c's zpass probe enable (rule R1)
    E.w32(S['OCC_gown_chk'], 1)
    E.stubs[0x188680] = ('MakeSpace', 2, lambda a: gd(0))        # (gpu_push.c on the device the layer reads)
    kick_at = []
    E.stubs[0x188180] = ('KickOff', 0, lambda a: kick_at.append(gcur()) or 0)
    ctx_rt = {}
    def _cs(a): d3d.append(('gpu_ctx_save', gcur())); ctx_rt['rt'] = (gd(0x40C), gd(0x410))
    def _cr(a):                                                  # (as gpu_ctx_restore: SetRenderTarget back when it differs)
        d3d.append(('gpu_ctx_restore', gcur()))
        if (gd(0x40C), gd(0x410)) != ctx_rt['rt']: gw(0x40C, ctx_rt['rt'][0]); gw(0x410, ctx_rt['rt'][1]); emit(surf_words(*ctx_rt['rt']))
    E.stubs[S['OCC_gpu_ctx_save']] = ('gpu_ctx_save', 0, _cs)    # (cdecl: the caller pops)
    E.stubs[S['OCC_gpu_ctx_restore']] = ('gpu_ctx_restore', 0, _cr)
    E.stubs[0x1830A0] = ('Clear', 6, lambda a: d3d.append(('clear', gcur())) or 0)
    E.w32(S['OCC_gpass_on'], 1); E.w32(S['OCC_gpass_va'], 0x83100000)
    path('gpass_run', lambda: E.call(S['OCC_gpass_run']), GOR['PASS'], GO_RS_ | GO_REPORT_ | GO_KEEPRT_, ['gpu_ctx_save', 'setrt', 'clear', 'gpu_ctx_restore'])
    E.w32(S['OCC_gpass_on'], 0)
    E.w32(S['OCC_gocc_stage'], 1); E.w32(S['OCC_gocc_va'], 0x83200000)
    vis.clear(); p0g = gd(0)
    path('gocc_frame_pass', lambda: E.call(S['OCC_gocc_frame_pass']), GOR['GOCC'], GO_DEFER | GO_REPORT_ | GO_KEEPRT_, None)
    check('085 gocc_frame_pass: save / SetRT / Clear / WAIT_FOR_IDLE + GET_REPORT (via gown_report) / restore inside GOR_GOCC, KickOff after',
          [n for n, _ in d3d] == ['save', 'setrt', 'clear', 'startpush', 'restore'] and kick_at == [0] and vis == [0x730]
          and E.r32(p0g + 4 * 4 + 8) == 0x000417D0, str(d3d))
    E.w32(S['OCC_gocc_stage'], 2); E.w32(S['OCC_gocc_entry2'], 0)
    path('gocc_post', lambda: E.call(S['OCC_gocc_post'], args=(1280, 720)), GOR['GOCC'], GO_DEFER | GO_REPORT_ | GO_KEEPRT_, COPY + ['startpush'])
    E.w32(S['OCC_gocc_stage'], 0); E.w32(S['OCC_gocc_va'], 0)
    rz = ck_(9); pz = gd(0); gw(0xC, 0x812); E.call(S['OCC_se_zpb']); pin = gd(0)
    gw(0xC, 0x12); E.call(S['OCC_se_zpb'])
    check('085 se_zpb (seam.c telem probe): CLEAR_REPORT_VALUE + zpass enable refused inside a D3D draw (GOK_REFUSED +1), pushed outside',
          pin == pz and ck_(9) == rz + 1 and E.r32(pz) == 0x000817C8 and gd(0) == pz + 12, '%x %x %x' % (pin, pz, E.r32(pz)))
    E.w32(S['OCC_gown_chk'], 0)
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
