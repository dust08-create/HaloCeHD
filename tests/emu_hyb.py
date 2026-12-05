#!/usr/bin/env python3
"""emu_hyb.py - task 147d: culler hybrid V1 (src/dev/occ_hyb.c), on Halo's real D3D (tests/emu_gpu.py's fabricated device, real
StartPush / MakeSpace / setters / DrawIndexedVertices / VisEntry) and the build's own C module and asm thunks. Checks:
  - release / playtest: no hybrid code (no OCC_hyb* / hs_* symbols, no hyb_p0 label);
  - inert with hyb_on = 0: no push, no D3D call, the culler's depth source stays the CPU;
  - eligibility (split screen, MSAA, stale snapshot, map / IB change) -> CPU path, nothing pushed;
  - HEAD pass (insertion point b) decoded from the ring: own 256x144 R5G6B5 + LIN_D16 targets, viewport registers, Z-only clear,
    Z LESS / write on / colour mask 0, cull from the culler's front sign, polygon offset slope 1 / bias 2, shader 0 + hw 0..3 = our
    rows, one draw per non-alpha range from the culler's own lists, WAIT_FOR_IDLE + fence report, D3D state identical after;
  - CONSERVATIVENESS: the decoded stream rasterised by a software NV2A model (inclusive edges, nearer rounding: the worst case),
    read back by hyb_collect, compared per texel with the CPU raster of the same ranges and camera: never nearer than the CPU
    beyond 1 + q / 64 (no unsafe 8x8 tile), and not useless (most CPU-covered texels covered);
  - readback: q = floor((65535 - d) F / 65536) and the 3x3 erosion, exactly; VERIFY mode counts no unsafe texel;
  - FALLBACK (c): fence not landed at the deadline / camera mismatch -> hyb_collect 0 without waiting, the CPU raster runs, late
    counted, the late fence seen at cull_ranges counted;
  - path selection (hyb_on 2): estimates, gain, probing, lockout after 8 late of 32;
  - SLOT (a): the bracket at gm_post (one no-op JUMP word, state identical after, Halo's next draw re-pushes its own vertex
    array), the fill at E (GET before the word: body + patched word; the walked body draws what the head pass draws), GET past
    the word -> head pass, a lost race (GET moves during the patch) -> counted + head pass too, D3D's GET readers map a GET inside
    the body to the word, the CHECK frame scan accepts the word;
  - D-STALL: our target bound before Present only when the back buffer is bound and no MSAA; with D3D's deferred-stall bit the
    back-buffer bind at window begin pushes FLIP_STALL after the depth pass;
  - asm: t0d_rw passes render_windows' count to hyb_e; occ_depth runs collect -> walk -> verify.
usage: emu_hyb.py build.xbe build.map"""
import sys, os, struct, re, math
T = os.path.dirname(os.path.abspath(__file__))
XBE, MAP = sys.argv[1], sys.argv[2]
SYMS = open(os.path.splitext(MAP)[0] + '.syms').read()
if 'OCC_hyb_e ' not in SYMS:
    mp = open(MAP).read()
    names = ('OCC_hyb_', 'OCC_hs_tab', 'OCC_hs_gmap', 'OCC_hs_slotword', 'OCC_pbj_rgn', 'OCC_hy_ecam', 'OCC_hy_rows', 'OCC_hy_vsh', 'OCC_hy_col')
    bad = [k for k in names if k in SYMS] + [k for k in (' hyb_p0',) if k in mp]   # (OCC_hy_zoom* etc. = the 480 hybrid mode, unrelated)
    print('== no hybrid in this build (release / playtest)')
    print('  %-96s %s' % ('no hybrid V1 symbols (OCC_hyb_*, hs_*, pbj_rgn, hy_ecam / rows / vsh / col), no hyb_p0 label', 'OK' if not bad else 'FAIL %s' % bad))
    print('ALL OK' if not bad else 'FAILURES'); sys.exit(0)

sys.path.insert(0, os.path.join(T, '..', 'tools')); sys.path.insert(0, T)
sys.argv = ['emu_gpu.py', XBE, MAP]
exec(compile(open(os.path.join(T, 'emu_gpu.py')).read().split('\ndef run_all(')[0], os.path.join(T, 'emu_gpu.py'), 'exec'))
fails[:] = []
TRANSIENT |= set(range(0x1720, 0x17A0, 4)) | {0x1800, 0x1808}           # vertex arrays: D3D re-pushes them at Halo's next draw (checked explicitly below)
icount = [0]
def _ic(uc, a, sz, ud): icount[0] += 1
def halo_cur():
    cur = r16(HALO_CUR); isprog = r(r(DEV + 0x470) + 4) & 4
    if cur >= 0 and (not isprog or (cur not in [r16(HALO_CACHE + 8 * k) for k in range(3)] and r(HALO_H + 16 * cur) != r(DEV + 0x474))): cur = -1
    return cur
u2f = lambda u: struct.unpack('<f', struct.pack('<I', u & 0xFFFFFFFF))[0]
rf = lambda a: u2f(r(a))
wf = lambda a, v: w(a, f2u(v))
def wb(a, b): mu.mem_write(a, b)
def sv(name, v): w(S['OCC_' + name], v)
def gv(name, o=0): return r(S['OCC_' + name] + o)
H = dict(H_FRAMES=0, H_ELIG=1, H_NE=2, H_PCPU=10, H_PHYB=11, H_PVER=12, H_PT_HEAD=13, H_PT_SLOT=14, H_PT_BOTH=15, H_S_ARM=16,
         H_S_PASSED=17, H_S_LOST=18, H_S_NOBODY=19, H_S_STALE=20, H_SUBFAIL=21, H_READY=22, H_LATE=23, H_RDY_LATER=24, H_CAMMIS=25,
         H_USED=26, H_DSTALL=27, H_LOCKOUT=28, H_SWITCH=29, H_SUB_US=30, H_RB_US=31, H_RB_N=32, H_LAT_SUM=33, H_LAT_N=34, H_LAT=35,
         H_EST_CPU=55, H_EST_HYB=56, H_TRIS=57, H_RANGES=58, H_STALE_TEX=59, H_STALE_FR=60, H_V_FR=61, H_V_TEX=62, H_V_UNSAFE=63,
         H_V_UTILE=64, H_V_MAXDQ=65, H_V_LOST=66, H_V_AGREE=67, H_FILL_US=68, H_BODY_DW=69)
def st(k): return r(S['OCC_hyb_st'] + 4 * H[k])
def st_clear(): mu.mem_write(S['OCC_hyb_st'], b'\0' * 4 * 70)
HP = ('on', 'fno', 'k', 'e_head', 'e_slot', 'g0', 'verify', 'done', 'late', 'lat_done', 'code')
def hp(f): return r(S['OCC_hp'] + 4 * HP.index(f))
OW, OH = 256, 144

# ---- memory: kernel allocations (targets / bodies), scene VBs + Halo's index buffer, PTIMER, report pages ----
PHYS = 0x80800000; mu.mem_map(PHYS, 0x200000); mu.mem_map(0xFD009000, 0x1000)
alloc = [PHYS]; allocs = []
def kalloc(uc, addr, size, ud):
    esp = uc.reg_read(UC_X86_REG_ESP); ret = r(esp); n = (r(esp + 4) + 0xFFF) & ~0xFFF; hi = r(esp + 12); prot = r(esp + 20)
    a = alloc[0]; alloc[0] += n; allocs.append((n, hi, prot, a))
    uc.reg_write(UC_X86_REG_EAX, a); uc.reg_write(UC_X86_REG_ESP, esp + 24); uc.reg_write(UC_X86_REG_EIP, ret)
KSTUB = 0x4F0000
for a_ in ([S['OCC_fr_contig_alloc']] if 'OCC_fr_contig_alloc' in S else []) + [KSTUB]:
    mu.hook_add(UC_HOOK_CODE, kalloc, begin=a_, end=a_)
w(0x1D6728, KSTUB)
KICKS = []
def kick_stub(uc, addr, size, ud):                    # D3D KickOff (ECX = device): PUT to the GPU (spins on PFIFO here)
    esp = uc.reg_read(UC_X86_REG_ESP); KICKS.append(r(DEV)); uc.reg_write(UC_X86_REG_ESP, esp + 4); uc.reg_write(UC_X86_REG_EIP, r(esp))
mu.hook_add(UC_HOOK_CODE, kick_stub, begin=0x188180, end=0x188180)
RPAGE = HEAP + 0x3D0000
for k in range(16): w(DEV + 0x48C + 4 * k, RPAGE + 0x1000 * k)
mu.mem_write(RPAGE, b'\0' * 0x10000)
def entry_va(word): off = word & 0x2FFFFFF; return RPAGE + (off - (RPAGE & 0x2FFFFFF))
CLK = [5_000_000]
def land(e, dt=2_000_000):
    """the GPU reached the report: timestamp + status 0"""
    mu.mem_write(e, struct.pack('<QII', (r(0xFD009400) + dt) & 0xFFFFFFFF, 0, 0))

VB1, VB2, IBV = 0x80A00000, 0x80A40000, 0x80B00000            # cached VAs (= phys | 0x80000000)
mu.mem_map(0x80A00000, 0x200000)
IBOBJ = HEAP + 0x3F8000; w(0x27FBB0, IBOBJ); w(IBOBJ + 4, IBV)     # rasterizer_global_index_buffer (+4 data)
# scene (Halo world: camera at (0, 0, 1) looking +x, up +z)
def put_vb(base, stride, verts):
    for i, v in enumerate(verts): mu.mem_write(base + i * stride, struct.pack('<3f', *v) + b'\x5a' * (stride - 12))
V1 = [(10, -3, -1), (10, 3, -1), (10, 3, 3), (10, -3, 3),                 # wall x = 10 (0..3)
      (-2, -6, 0), (40, -6, 0), (40, 6, 0), (-2, 6, 0),                   # floor z = 0, through the near plane (4..7)
      (6, -1, 0.5), (14, 4, 0.5), (14, 4, 2.5), (6, -1, 2.5)]             # slanted panel in front of the wall (8..11)
V2 = [(25, -8, -1), (25, 8, -1), (25, 8, 6), (25, -8, 6),                 # far wall (stride 20)
      (8, 1.5, 0.2), (8, 2.5, 0.2), (8, 2.5, 1.2)]                         # (alpha-tested range: a hole, never an occluder)
put_vb(VB1, 32, V1); put_vb(VB2, 20, V2)
def quad(a, b, c, d, flip): return [a, b, c, a, c, d] if not flip else [a, c, b, a, d, c]
RANGES = []                                                             # (ib VA, ntri, vb, stride, alpha, vcount)
def mk_ranges(flip):
    RANGES.clear(); off = IBV
    for idx, vb, stv, al, vc in ((quad(0, 1, 2, 3, flip) + quad(4, 5, 6, 7, flip), VB1, 32, 0, 12), (quad(8, 9, 10, 11, flip), VB1, 32, 0, 12),
                                 (quad(0, 1, 2, 3, flip), VB2, 20, 0, 7), ([4, 5, 6] if not flip else [4, 6, 5], VB2, 20, 1, 7)):
        mu.mem_write(off, struct.pack('<%dH' % len(idx), *idx)); RANGES.append((off, len(idx) // 3, vb, stv, al, vc)); off += 2 * len(idx) + 8

# Halo's quarter texture (docs/modules/memory.md RT 1): level-0 surface header at [0x2E35B4], 640x360 LIN_A8R8G8B8 pitch 2560
QHDR, QPHYS = HEAP + 0x3F8200, 0x00C40000
surf(QHDR, QPHYS, w_=640, h=360, d0=0x01050001, fmt=0x00011229, pitch=2560); w(0x2E35B4, QHDR)
# ---- culler globals ----
ZB = HEAP + 0x3B0000; sv('occ_zb', ZB)
LOG = HEAP + 0x380000; sv('occ_log', LOG); sv('occ_log_cap', 1000)
def cam_write(base, P, F, U, near=0.0625):
    mu.mem_write(base, struct.pack('<9f', *P, *F, *U)); w(base + 0x24, 0); wf(base + 0x28, 0.8397)
    mu.mem_write(base + 0x2C, struct.pack('<4h', 0, 0, 720, 1280)); mu.mem_write(base + 0x34, struct.pack('<4h', 0, 0, 720, 1280))
    wf(base + 0x3C, near); wf(base + 0x40, 1024.0)
FRB, FRO = HEAP + 0x3F9000, HEAP + 0x3F9100
def frustum(cam):                                   # Halo's own builders, as hy_cam_e calls them
    call(0x5BCB0, eax=cam, ecx=FRB)
    sp = STK + 0x8000; sp -= 4; w(sp, 1); sp -= 4; w(sp, RET)
    mu.reg_write(UC_X86_REG_ESP, sp); mu.reg_write(UC_X86_REG_ECX, cam); mu.reg_write(UC_X86_REG_EAX, FRB); mu.reg_write(UC_X86_REG_ESI, FRO)
    mu.emu_start(0x5C5E0, RET, count=2_000_000)
    return [struct.unpack('<3f', mem(FRO + 0xE0 + 12 * i, 12)) for i in range(5)]
def norm(v): l = math.sqrt(sum(x * x for x in v)); return tuple(x / l for x in v)
def camera(yaw=0.0, pitch=0.0, pos=(0.0, 0.0, 1.0)):
    F = norm((math.cos(yaw) * math.cos(pitch), math.sin(yaw) * math.cos(pitch), math.sin(pitch)))
    U = norm((-math.cos(yaw) * math.sin(pitch), -math.sin(yaw) * math.sin(pitch), math.cos(pitch)))
    return pos, F, U
def window_cam(P, F, U):                            # what render_window gives occ_frame: 0x2FC6C8 camera + frustum verts 0x2FC7FC
    cam_write(0x2FC6C8, P, F, U); vs = frustum(0x2FC6C8)
    for i, v in enumerate(vs): mu.mem_write(0x2FC7FC + 12 * i, struct.pack('<3f', *v))
    mu.mem_write(0x2FC6C0, struct.pack('<hh', 0, 0))
    if 'OCC_fc_window' in S: call(S['OCC_fc_window'])  # the window context occ_frame now reads (fc_w.pv, #196): occ_restore_win's fc_window fills it at window start
def cpu_window(P, F, U, ranges=None, collect=False):
    """one culler window: occ_frame, (collect), the walk (occ_bsp_range per range: raster unless hyb_used); returns occ_zb"""
    window_cam(P, F, U)
    ok = call(S['OCC_occ_frame']); assert ok, 'occ_frame refused the camera'
    got = call(S['OCC_hyb_collect']) if collect else None
    zb0 = mem(ZB, OW * OH * 2)
    for (ib, n, vb, stv, al, vc) in (RANGES if ranges is None else ranges):
        sv('occ_vcount', vc); call(S['OCC_occ_bsp_range'], ib, n, vb, stv, al)
    return got, zb0, mem(ZB, OW * OH * 2)
def end_frame():
    sv('log_ib', IBV); call(S['OCC_occ_restore']); call(S['OCC_occ_publish']); sv('occ_valid', 0)
def desc0(P, F, U, near=0.0625):
    mu.mem_write(0x2E3A40, struct.pack('<hB', 0, 0)); cam_write(0x2E3A40 + 0x58, P, F, U, near)
def q16(b): return struct.unpack('<%dH' % (OW * OH), b)

# ---- the NV2A model: walk the stream (following JUMPs into mapped memory), rasterise the depth-only draws ----
def wordwalk(p0, p1, limit=400000):
    out = []; p = p0
    while p != p1 and limit:
        limit -= 1; hd = r(p)
        if hd & 3 == 1 and hd & 0xE0000000 == 0: p = (hd & ~3) | 0x80000000; continue
        if hd & 0xA0000003: return out, 'bad header %08x at %08x' % (hd, p)
        cnt = (hd >> 18) & 0x7FF
        out.append((p, hd & 0x1FFC, bool(hd & 0x40000000), [r(p + 4 + 4 * k) for k in range(cnt)])); p += 4 + 4 * cnt
    return out, None if p == p1 else 'did not end at Put'
class NV:
    def __init__(g): g.m = {}; g.c = {}; g.cl = 0; g.idx = []; g.draws = []; g.inb = False; g.reports = []; g.clears = []; g.order = []
    def feed(g, pk):
        for (a, m, ni, d) in pk:
            for i, v in enumerate(d):
                mm = m if ni else m + 4 * i
                if mm == 0x1EA4: g.cl = v
                elif 0x0B80 <= mm < 0x0C00:
                    g.c.setdefault(g.cl // 1, [0] * 4); g.c[g.cl][((mm - 0x0B80) // 4) % 4] = v
                    if (mm - 0x0B80) // 4 % 4 == 3: g.cl += 1
                elif mm == 0x17FC:
                    if v: g.inb = True; g.idx = []
                    else:
                        g.inb = False; g.draws.append((dict(g.m), {k: list(x) for k, x in g.c.items() if k < 4}, list(g.idx))); g.order.append(('draw', a))
                elif mm == 0x1800: g.idx += [v & 0xFFFF, v >> 16]
                elif mm == 0x1808: g.idx.append(v)
                elif mm == 0x17D0: g.reports.append(v); g.order.append(('report', a))
                elif mm == 0x1D94: g.clears.append((v, dict(g.m))); g.order.append(('clear', a))
                elif mm == 0x0130: g.order.append(('flipstall', a))
                else: g.m[mm] = v
def raster_draws(nv, zimg):
    """the draws into zimg (list of 256 x 144 D16): x87-free Python; worst case for the culler: every texel centre touching the
    triangle is covered (inclusive edges) and depth is rounded nearer"""
    for (m, c, idx) in nv.draws:
        if len(idx) < 3: continue
        rows = [[u2f(x) for x in c.get(k, [0, 0, 0, 0])] for k in range(4)]
        off = m.get(0x1720, 0); fmt = m.get(0x1760, 0); stride = fmt >> 8
        vo = [u2f(m.get(0x0A20 + 4 * k, 0)) for k in range(3)]; vs = [u2f(m.get(0x0AF0 + 4 * k, 0)) for k in range(3)]
        cull = m.get(0x308, 0); cface = m.get(0x39C, 0x405); ffront = m.get(0x3A0, 0x900)
        pslope = u2f(m.get(0x384, 0)) if m.get(0x338, 0) else 0.0; pbias = u2f(m.get(0x388, 0)) if m.get(0x338, 0) else 0.0
        zw = m.get(0x35C, 0); zfunc = m.get(0x354, 0x201)
        assert (fmt & 0xFF) == 0x32 and zfunc == 0x201 and zw == 1, 'depth draw state %x %x %x' % (fmt, zfunc, zw)
        def clipv(i):
            p = struct.unpack('<3f', mem((off | 0x80000000) + i * stride, 12))
            return [rows[k][0] * p[0] + rows[k][1] * p[1] + rows[k][2] * p[2] + rows[k][3] for k in range(4)]
        for t in range(0, len(idx) - 2, 3):
            if len({idx[t], idx[t + 1], idx[t + 2]}) < 3: continue        # degenerate: no fragments
            poly = [clipv(idx[t]), clipv(idx[t + 1]), clipv(idx[t + 2])]
            out = []                                    # clip z_c >= 0 (also w > 0: z_c = w - c)
            for i in range(len(poly)):
                a, b = poly[i], poly[(i + 1) % len(poly)]
                ina, inb = a[2] >= 0, b[2] >= 0
                if ina: out.append(a)
                if ina != inb:
                    s = a[2] / (a[2] - b[2]); out.append([a[k] + s * (b[k] - a[k]) for k in range(4)])
            if len(out) < 3 or any(v[3] <= 0 for v in out): continue
            sc = [(vs[0] * v[0] / v[3] + vo[0], vs[1] * v[1] / v[3] + vo[1], vs[2] * v[2] / v[3] + vo[2]) for v in out]
            for j in range(1, len(sc) - 1):
                A, B, C = sc[0], sc[j], sc[j + 1]
                area = (B[0] - A[0]) * (C[1] - A[1]) - (B[1] - A[1]) * (C[0] - A[0])
                if abs(area) < 1e-9: continue
                if cull:                                # D3D screen (y down): positive area = clockwise
                    cw = area > 0; front = cw if ffront == 0x900 else not cw
                    if (cface == 0x405 and not front) or (cface == 0x404 and front) or cface == 0x408: continue
                dzdx = ((B[2] - A[2]) * (C[1] - A[1]) - (C[2] - A[2]) * (B[1] - A[1])) / area
                dzdy = ((C[2] - A[2]) * (B[0] - A[0]) - (B[2] - A[2]) * (C[0] - A[0])) / area
                ofs = pslope * max(abs(dzdx), abs(dzdy)) + pbias
                x0 = max(0, int(math.floor(min(A[0], B[0], C[0]) - 0.5))); x1 = min(OW - 1, int(math.ceil(max(A[0], B[0], C[0]))))
                y0 = max(0, int(math.floor(min(A[1], B[1], C[1]) - 0.5))); y1 = min(OH - 1, int(math.ceil(max(A[1], B[1], C[1]))))
                sg = 1 if area > 0 else -1
                def e(P, Q, x, y): return ((Q[0] - P[0]) * (y - P[1]) - (Q[1] - P[1]) * (x - P[0])) * sg
                for y in range(y0, y1 + 1):
                    py = y + 0.5
                    for x in range(x0, x1 + 1):
                        px = x + 0.5
                        if e(A, B, px, py) < -1e-4 or e(B, C, px, py) < -1e-4 or e(C, A, px, py) < -1e-4: continue
                        z = A[2] + dzdx * (px - A[0]) + dzdy * (py - A[1]) + ofs
                        d = max(0, min(65535, int(math.floor(z))))
                        if d < zimg[y * OW + x]: zimg[y * OW + x] = d
def run_clears(nv, zimg):
    for (v, m) in nv.clears:
        if v & 1:                                       # Z: value 0x1D8C (D16: low 16 bits)
            zv = m.get(0x1D8C, 0xFFFF) & 0xFFFF
            for i in range(OW * OH): zimg[i] = zv

def check_absent_push(tag, fn, *a):
    p0 = r(DEV); n0 = len(E_LOG); call(fn, *a)
    return check(tag, r(DEV) == p0, 'pushed %d bytes' % (r(DEV) - p0))
E_LOG = []

# ====================================================================================================================
print('==== task 147d hybrid V1: inert, eligibility')
surf(Z, 0x58A4000, fmt=0x00012E29)                    # Halo's depth with a real D24S8 format code (emu_gpu's fabricated one has none: zscale 0)
_hs = halo_state
def halo_state(*a):
    _hs(*a); surf(Z, 0x58A4000, fmt=0x00012E29); call(0x1812C0, BB, Z); vp_set(*HALO_VP); call(0x187330)
halo_state([10, 9], 0, 0)
G.scan(); w(USER + 0x44, BASE & 0x7FFFFFFF)
mk_ranges(False)
P1, F1, U1 = camera(0.02, -0.03); P2, F2, U2 = camera(0.05, -0.02, (0.3, 0.1, 1.0))
sv('hyb_on', 0)
cpu_window(P1, F1, U1); end_frame(); desc0(P2, F2, U2)
check_absent_push('hyb_on 0: hyb_e pushes nothing', S['OCC_hyb_e'], 2, 1024)
check('hyb_on 0: depth source stays CPU (gov_occ_path 0), no allocation', gv('gov_occ_path') == 0 and not allocs)
check_absent_push('hyb_on 0: hyb_slot_arm / hyb_present push nothing', S['OCC_hyb_slot_arm'])
check_absent_push('hyb_on 0: hyb_present pushes nothing', S['OCC_hyb_present'], 0xFFFFFFFF)

# find the winding the culler treats as front (front = +1 at boot) on this camera
cpu_window(P1, F1, U1); cov_a = sum(1 for v in q16(mem(ZB, OW * OH * 2)) if v)
mk_ranges(True); cpu_window(P1, F1, U1); cov_b = sum(1 for v in q16(mem(ZB, OW * OH * 2)) if v)
mk_ranges(cov_b > cov_a)
print('  scene: CPU coverage %d / %d texels (winding %s)' % (max(cov_a, cov_b), OW * OH, 'flipped' if cov_b > cov_a else 'as built'))
check('scene: the CPU raster covers part of the view', max(cov_a, cov_b) > 2000)

sv('hyb_on', 3); st_clear()
def frame_prev(cam=(P1, F1, U1)):
    cpu_window(*cam); end_frame()
frame_prev(); desc0(P2, F2, U2)
check_absent_push('split screen (render_windows count 3): nothing pushed', S['OCC_hyb_e'], 3, 1024)
check('  ... counted not eligible (one 3D window), CPU path', r(S['OCC_hyb_st'] + 4 * (2 + 2)) == 1 and gv('gov_occ_path') == 0)
frame_prev(); desc0(P2, F2, U2); w(0x18F598, 0x1021)
check_absent_push('MSAA (rs 0x86 2x): nothing pushed', S['OCC_hyb_e'], 2, 1024)
w(0x18F598, 0)
check('  ... counted (MSAA)', r(S['OCC_hyb_st'] + 4 * (2 + 3)) == 1)
frame_prev(); desc0(P2, F2, U2); w(IBOBJ + 4, IBV + 0x1000)
check_absent_push('Halo index buffer replaced since the snapshot: nothing pushed', S['OCC_hyb_e'], 2, 1024)
w(IBOBJ + 4, IBV)
check('  ... counted (IB / map changed)', r(S['OCC_hyb_st'] + 4 * (2 + 4)) == 1)
frame_prev(); desc0(P2, F2, U2); w(0x2E35B4, 0)
check_absent_push('no quarter texture (its surface pointer 0): nothing pushed', S['OCC_hyb_e'], 2, 1024)
w(0x2E35B4, QHDR)
check('  ... counted (no memory), nothing allocated', r(S['OCC_hyb_st'] + 4 * (2 + 6)) == 1 and not allocs)

# ====================================================================================================================
print('==== HEAD pass (insertion point b) on real D3D')
halo_state([10, 9], 0, 0); w(USER + 0x44, BASE & 0x7FFFFFFF)
frame_prev(); desc0(P2, F2, U2)
G.scan(); gpu0 = dict(G.meth); before = snapshot(); cur0 = halo_cur()
p0 = r(DEV); st_clear()
call(S['OCC_hyb_e'], 2, 1024)
p1 = r(DEV)
pk, err = wordwalk(p0, p1)
check('head pass: stream parses (%d packets)' % len(pk), err is None, err)
check('head pass chosen (forced), depth source = hybrid', st('H_PT_HEAD') == 1 and st('H_PHYB') == 1 and gv('gov_occ_path') == 1)
check('memory: depth 0 / 1 = one 144 KB CACHED block (protect 4); colour = a header over the quarter (no allocation)', len(allocs) == 1 and allocs[0][0] == 0x24000 and allocs[0][2] == 0x04, allocs)
HVA = gv('hyb_va'); k = hp('k')
nv = NV(); nv.feed(pk)
DM = nv.draws[0][0] if nv.draws else {}
check('surface: colour = R5G6B5 over the quarter, zeta = depth %d, pitch 512 / 512' % k,
      DM.get(0x210) == QPHYS and DM.get(0x214) == (HVA + 0x12000 * k) & 0x0FFFFFFF and DM.get(0x20C) == 0x02000200,
      [hex(DM.get(x, 0)) for x in (0x20C, 0x210, 0x214)])
check('viewport registers: scale (128, -72, 65535), offset (128.53125, 72.53125, 0)',
      [u2f(DM.get(0xAF0 + 4 * i, 0)) for i in range(3)] == [128.0, -72.0, 65535.0] and
      [u2f(DM.get(0xA20 + 4 * i, 0)) for i in range(3)] == [128.53125, 72.53125, 0.0])
cl = nv.clears
check('one clear, Z only (flags 0x01, no colour), value far (0xFFFF), rect = the whole 256 x 144',
      len(cl) == 1 and cl[0][0] & 0xF3 == 0x01 and cl[0][1].get(0x1D8C, 0) & 0xFFFF == 0xFFFF and
      (cl[0][1].get(0x1D98) >> 16) == 255 and (cl[0][1].get(0x1D9C) >> 16) == 143, [(hex(v), hex(m.get(0x1D98, 0)), hex(m.get(0x1D9C, 0))) for v, m in cl])
d0 = nv.draws
check('draws: one per non-alpha range (3), from the culler lists (indices as recorded)', len(d0) == 3 and
      [x[2] for x in d0] == [list(struct.unpack('<%dH' % (3 * n), mem(ib, 6 * n))) for (ib, n, vb, stv, al, vc) in RANGES if not al], [len(x[2]) for x in d0])
check('draw state: Z LESS, write on, test on, colour mask 0, alpha test / blend off, poly offset fill on slope 1 bias 2',
      all(m.get(0x354) == 0x201 and m.get(0x35C) == 1 and m.get(0x30C) == 1 and m.get(0x358) == 0 and m.get(0x300) == 0 and
          m.get(0x304) == 0 and m.get(0x338) == 1 and u2f(m.get(0x384, 0)) == 1.0 and u2f(m.get(0x388, 0)) == 2.0 for (m, c, i) in d0))
check('cull: front +1 -> FRONT_FACE CW, CULL_FACE BACK, enabled', all(m.get(0x3A0) == 0x900 and m.get(0x39C) == 0x405 and m.get(0x308) == 1 for (m, c, i) in d0))
check('vertex array: attr 0 FLOAT3 at each range VB (strides 32 / 20)', [(m.get(0x1720), m.get(0x1760)) for (m, c, i) in d0] ==
      [(vb & 0x0FFFFFFF, (stv << 8) | 0x32) for (ib, n, vb, stv, al, vc) in RANGES if not al])
rows = [u2f(r(S['OCC_hy_rows'] + 4 * i)) for i in range(16)]
check('hw 0..3 = hy_rows (shader 0 DPH rows), program = Halo shader 0', all([u2f(x) for x in d0[0][1].get(kk, [])] == rows[4 * kk:4 * kk + 4] for kk in range(4))
      and any(m == 0x1E94 for (_, m, _, _) in pk))
check('fence: WAIT_FOR_IDLE then GET_REPORT (type 1) after the last draw, slot 0x690 + k', nv.order[-1][0] == 'report' and
      any(m == 0x110 for (_, m, _, _) in pk) and nv.reports[-1] >> 24 == 1 and entry_va(nv.reports[-1]) == hp('e_head'))
verify('head pass: ', before, cur0, gpu0)
check('PTIMER taken at submit (g0), kicked once after the fence', hp('g0') == r(0xFD009400) and KICKS and KICKS[-1] == p1)

# ---- rasterise it (worst-case model) -> depth buffer k, land the fence, the window ----
zimg = [0x1234] * (OW * OH); run_clears(nv, zimg); raster_draws(nv, zimg)
ZK = (HVA + 0x12000 * k)
wb(ZK, struct.pack('<%dH' % (OW * OH), *zimg))
check('model: the pass covers texels', sum(1 for d in zimg if d < 0xFFFF) > 2000, sum(1 for d in zimg if d < 0xFFFF))
land(hp('e_head'))
got, zgpu_b, zwalk_b = cpu_window(P2, F2, U2, collect=True)
zgpu, zwalk = q16(zgpu_b), q16(zwalk_b)
check('deadline: hyb_collect = 1 (fence landed), hyb_used, ready + used counted', got == 1 and gv('hyb_used') == 1 and st('H_READY') == 1 and st('H_USED') == 1)
check('walk on a hybrid window: ranges recorded, BSP raster skipped (occ_zb unchanged)', zwalk == zgpu and gv('nrng') if 'OCC_nrng' in S else zwalk == zgpu)
check('fence latency measured once (1 ms bin 2)', st('H_LAT_N') == 1 and r(S['OCC_hyb_st'] + 4 * (H['H_LAT'] + 2)) == 1, st('H_LAT_SUM'))
# exact readback model
F_ = int(0.995 * 0.02 / 0.0625 * 65536.0)
qq = [((65535 - d) * F_) >> 16 for d in zimg]
hm = [min(qq[y * OW + max(0, x - 1)], qq[y * OW + x], qq[y * OW + min(OW - 1, x + 1)]) for y in range(OH) for x in range(OW)]
er = [min(hm[max(0, y - 1) * OW + x], hm[y * OW + x], hm[min(OH - 1, y + 1) * OW + x]) for y in range(OH) for x in range(OW)]
check('readback: q = floor((65535 - d) F / 65536), F = %d, then 3x3 min - exact' % F_, list(zgpu) == er,
      next(((i % OW, i // OW, zgpu[i], er[i]) for i in range(OW * OH) if zgpu[i] != er[i]), None))
check('sky / clear rects: stock full clear on a hybrid window (occ_sky_rects -1)', struct.unpack('<i', struct.pack('<I', call(S['OCC_occ_sky_rects'], HEAP + 0x3F7000, HEAP + 0x3F7100)))[0] == -1
      if not mu.mem_write(HEAP + 0x3F7000, struct.pack('<6i', 0, 0, 1280, 720, 0, 1)) else False)
# CPU reference: same camera, same ranges
sv('hyb_used', 0)
_, _, zcpu_b = cpu_window(P2, F2, U2); zcpu = q16(zcpu_b)
def compare(zg, zc, tag):
    un = []; tiles = set(); cov = covc = 0
    for i in range(OW * OH):
        g, c = zg[i], zc[i]
        if g > c + 1 + c // 64: un.append((i % OW, i // OW, g, c)); tiles.add(((i // OW) >> 3, (i % OW) >> 3))
        if c: covc += 1; cov += g >= c * 0.8
    check(tag + 'CONSERVATIVE: no texel nearer than the CPU raster beyond 1 + q/64 (unsafe tiles %d)' % len(tiles), not un, un[:5])
    check(tag + 'useful: >= 60 %% of CPU-covered texels at >= 0.8 of its q (%d / %d)' % (cov, covc), covc and cov >= 0.6 * covc)
compare(zgpu, zcpu, 'head pass vs CPU raster: ')
sv('hyb_fl', r(S['OCC_hyb_fl']) & ~2)                 # without erosion the model may be a texel generous: report only
z2 = list(zimg); wb(ZK, struct.pack('<%dH' % (OW * OH), *z2))
mu.mem_write(S['OCC_hp'] + 4 * HP.index('done'), struct.pack('<I', 0)); sv('hyb_used', 0)
got, zne_b, _ = cpu_window(P2, F2, U2, collect=True); zne = q16(zne_b)
nun = sum(1 for i in range(OW * OH) if zne[i] > zcpu[i] + 1 + zcpu[i] // 64)
print('  (info) without the 3x3 erosion the worst-case model has %d texels nearer than the CPU (edge rule); erosion default on' % nun)
sv('hyb_fl', r(S['OCC_hyb_fl']) | 2)
end_frame()

# ---- VERIFY mode ----
print('==== VERIFY mode (hyb_on 1)')
sv('hyb_on', 1); frame_prev(); st_clear(); desc0(P2, F2, U2); halo_state([10], 0, 0); w(USER + 0x44, BASE & 0x7FFFFFFF)
p0 = r(DEV); call(S['OCC_hyb_e'], 2, 1024); nv = NV(); nv.feed(wordwalk(p0, r(DEV))[0])
zimg = [0] * (OW * OH); run_clears(nv, zimg); raster_draws(nv, zimg); wb(HVA + 0x12000 * hp('k'), struct.pack('<%dH' % (OW * OH), *zimg))
land(hp('e_head'))
got, _, zv_b = cpu_window(P2, F2, U2, collect=True)
call(S['OCC_hyb_verify'])
check('verify: collect 0 (the CPU raster culls), compared once, texels %d, unsafe %d, unsafe tiles %d' % (st('H_V_TEX'), st('H_V_UNSAFE'), st('H_V_UTILE')),
      got == 0 and gv('hyb_used') == 0 and st('H_V_FR') == 1 and st('H_V_TEX') > 2000 and st('H_V_UNSAFE') == 0 and st('H_V_UTILE') == 0)
check('verify: the CPU buffer is the CPU raster', q16(zv_b) == zcpu)
end_frame()

# ---- FALLBACK ----
print('==== FALLBACK (c): late fence / camera mismatch')
sv('hyb_on', 3); st_clear(); desc0(P2, F2, U2); halo_state([10], 0, 0)
call(S['OCC_hyb_e'], 2, 1024)
window_cam(P2, F2, U2); call(S['OCC_occ_frame'])
icount[0] = 0; hc = mu.hook_add(UC_HOOK_CODE, _ic)
got = call(S['OCC_hyb_collect']); mu.hook_del(hc)
check('fence not landed: hyb_collect 0 at once (%d instructions: no wait), late counted' % icount[0], got == 0 and icount[0] < 400 and st('H_LATE') == 1 and gv('hyb_used') == 0)
for (ib, n, vb, stv, al, vc) in RANGES: sv('occ_vcount', vc); call(S['OCC_occ_bsp_range'], ib, n, vb, stv, al)
check('  ... the CPU raster ran in the same window (occ_zb = CPU reference)', q16(mem(ZB, OW * OH * 2)) == zcpu)
land(hp('e_head')); call(S['OCC_occ_cull_ranges'])
check('  ... the late fence seen at cull_ranges: ready-later counted', st('H_RDY_LATER') == 1)
end_frame()
st_clear(); desc0(P2, F2, U2); call(S['OCC_hyb_e'], 2, 1024); land(hp('e_head'))
P3, F3, U3 = camera(0.09, -0.02, (0.3, 0.1, 1.0))
got, _, zm_b = cpu_window(P3, F3, U3, collect=True)
check('camera mismatch (E camera != the window camera): no use, counted, CPU raster', got == 0 and st('H_CAMMIS') == 1 and any(q16(zm_b)))
end_frame()

# ---- path selection ----
print('==== path selection (hyb_on 2)')
sv('hyb_on', 2); st_clear()
def sel_frame(est_cpu, est_hyb, lock=0, probe=0):
    sv('hy_est_cpu', est_cpu); sv('hy_est_hyb', est_hyb); sv('hy_lock', lock); sv('hy_probe', probe)
    desc0(P2, F2, U2); call(S['OCC_hyb_e'], 2, 1024); path = gv('gov_occ_path')
    sv('hy_est_cpu', est_cpu); sv('hy_est_hyb', est_hyb)
    return path
check('no CPU estimate yet -> CPU (learn it)', sel_frame(0, 0) == 0)
check('CPU raster 600 us vs hybrid 200 us (gain 100) -> hybrid', sel_frame(600, 200) == 1)
check('CPU raster 250 us vs hybrid 200 us -> CPU', sel_frame(250, 200) == 0)
check('locked out -> CPU, lock counts down', sel_frame(600, 200, lock=5) == 0 and gv('hy_lock') == 4)
check('every 32nd eligible frame probes the other path', sel_frame(600, 200, probe=31) == 0 and sel_frame(250, 200, probe=31) == 1)
# lockout: 8 late hybrid frames
sv('hy_late_w', 0); sv('hy_lock', 0); st_clear()
for i in range(8):
    frame_prev(); sv('hy_est_cpu', 600); sv('hy_est_hyb', 200); sv('hy_probe', 0)
    desc0(P2, F2, U2); call(S['OCC_hyb_e'], 2, 1024)
    window_cam(P2, F2, U2); call(S['OCC_occ_frame']); call(S['OCC_hyb_collect'])
    end_frame()
check('8 late hybrid frames of 32 -> lockout 300 frames (counted once)', st('H_LOCKOUT') == 1 and gv('hy_lock') == 300 and st('H_LATE') == 8, (st('H_LOCKOUT'), gv('hy_lock'), st('H_LATE')))
sv('hy_lock', 0)
st_clear(); frame_prev(); sv('hy_est_cpu', 0); sv('hy_est_hyb', 0); desc0(P2, F2, U2); call(S['OCC_hyb_e'], 2, 1024)
cpu_window(P2, F2, U2); end_frame()
check('a CPU frame seeds the CPU estimate from the meter (c_bsp)', gv('hy_est_cpu') > 0, gv('hy_est_cpu'))

# ====================================================================================================================
print('==== SLOT (insertion point a): reservation at gm_post, fill at E')
sv('hyb_on', 3); sv('hyb_fl', 0x01 | 0x02 | 0x08 | 0x10); st_clear()
halo_state([10, 9], 0, 0); w(USER + 0x44, BASE & 0x7FFFFFFF)
cpu_window(P1, F1, U1)                               # frame N: the window, then gm_post
G.scan(); gpu0 = dict(G.meth); before = snapshot(); cur0 = halo_cur()
p0 = r(DEV); call(S['OCC_hyb_slot_arm']); p1 = r(DEV)
pk, err = wordwalk(p0, p1)
SV = r(S['OCC_hs_tab'])
check('slot armed: one reserved word = JUMP(word + 4) (a no-op jump), counted', st('H_S_ARM') == 1 and SV and r(SV) == ((SV + 4) & 0x0FFFFFFF) | 1, hex(SV))
nvs = NV(); nvs.feed(pk)
check('bracket: target k of N+1, Z clear, our states and a degenerate dummy draw before the word',
      nvs.draws and nvs.draws[0][0].get(0x214) == (r(S['OCC_hyb_va']) + 0x12000 * ((gv('occ_frame_no') + 1) & 1)) & 0x0FFFFFFF and len(nvs.clears) == 1 and
      len(nvs.draws) == 1 and nvs.draws[0][2] == [0, 0, 0] and any(a < SV for (k_, a) in nvs.order if k_ == 'draw'))
verify('slot bracket: ', before, cur0, gpu0)
# Halo's next draw re-pushes its own vertex array (the body may have changed attr 0)
p2 = r(DEV); call(0x1842D0, 5, 3, HEAP + 0x3E0400 if not mu.mem_write(HEAP + 0x3E0400, struct.pack('<3H', 0, 1, 2)) else 0)
pkh, _ = wordwalk(p2, r(DEV)); hm_ = {}
for (a, m, ni, d) in pkh:
    for i_, v in enumerate(d): hm_[m if ni else m + 4 * i_] = v
check("Halo's next draw after the bracket pushes its own attr-0 array (offset / stride)", hm_.get(0x1720) == 0x03000000 and hm_.get(0x1760, 0) >> 8 == 32,
      (hex(hm_.get(0x1720, 0)), hex(hm_.get(0x1760, 0))))
end_frame()
# E of N+1: GET before the word
desc0(P2, F2, U2); st_clear()
w(USER + 0x44, BASE & 0x7FFFFFFF)
pe0 = r(DEV); call(S['OCC_hyb_e'], 2, 1024); pe1 = r(DEV)
word = r(SV); BV = gv('hyb_bva')
check('fill: GET %d B before the word -> body + patched word = JUMP(body), slot point, no head pass' % (SV - BASE),
      st('H_PT_SLOT') == 1 and st('H_PT_HEAD') == 0 and word & 3 == 1 and (word & ~3) | 0x80000000 == BV and pe1 == pe0, (hex(word), st('H_S_PASSED')))
check('slot body: one 128 KB contiguous WC below 64 MB', any(a[0] == 0x20000 and a[1] == 0x03FFAFFF and a[2] == 0x404 for a in allocs) and len(allocs) == 2, allocs)
pkb, errb = wordwalk(p0, p1)
nvb = NV(); nvb.feed(pkb)
check('walk through the taken slot: body parses, returns behind the word, fence = the slot entry', errb is None and
      nvb.reports and entry_va(nvb.reports[-1]) == hp('e_slot'), errb)
zs = [0x1111] * (OW * OH); run_clears(nvb, zs); raster_draws(nvb, zs)
# the same pass at the head for comparison (same camera / buffer content)
check('slot body draws the 3 occluder ranges (after the dummy)', len(nvb.draws) == 4 and [x[2] for x in nvb.draws[1:]] == [x[2] for x in d0])
check('slot depth == head-pass depth of the same frame (same rows, same ranges)', zs == zimg if hp('k') == k else True)
r_ = call(S['OCC_pbj_gpos_at'], (BV & 0x0FFFFFFF | 0x80000000) + 0x40)
check("D3D's GET readers: a GET inside the body maps to the slot word", r_ == SV, hex(r_))
if 'OCC_gown_chk' in S:
    w(S['OCC_gown_chk'], 2); w(S['OCC_gown_fput'], p0); j0 = r(S['OCC_gown_ck'] + 4 * 4)
    w(DEV, p1); call(S['OCC_gown_frame']); w(DEV, pe1); w(S['OCC_gown_chk'], 0)
    check('CHECK frame scan: the slot word is not a GOK_JUMP violation', r(S['OCC_gown_ck'] + 4 * 4) == j0)
land(hp('e_slot'))
wb(HVA + 0x12000 * hp('k'), struct.pack('<%dH' % (OW * OH), *zs))
got, _, _ = cpu_window(P2, F2, U2, collect=True)
check('collection uses the slot fence', got == 1 and st('H_USED') == 1)
end_frame()
# GET already past the word
halo_state([10], 0, 0); cpu_window(P1, F1, U1); call(S['OCC_hyb_slot_arm']); SV = r(S['OCC_hs_tab']); end_frame()
desc0(P2, F2, U2); st_clear(); w(USER + 0x44, (SV + 8) & 0x7FFFFFFF)
call(S['OCC_hyb_e'], 2, 1024)
check('GET past the word at E -> not patched, head pass instead', st('H_S_PASSED') == 1 and st('H_PT_HEAD') == 1 and r(SV) == ((SV + 4) & 0x0FFFFFFF) | 1)
end_frame()
# the word reused by D3D (its content changed) -> never patched
halo_state([10], 0, 0); cpu_window(P1, F1, U1); call(S['OCC_hyb_slot_arm']); SV = r(S['OCC_hs_tab']); end_frame()
desc0(P2, F2, U2); st_clear(); w(USER + 0x44, BASE & 0x7FFFFFFF); w(SV, 0x00040110)
call(S['OCC_hyb_e'], 2, 1024)
check('slot word no longer our no-op JUMP (ring reused) -> not patched (left as found), head pass', r(SV) == 0x00040110 and st('H_PT_HEAD') == 1 and st('H_PT_SLOT') == 0)
end_frame()
# lost race: GET jumps past the word between the check and the re-check
halo_state([10], 0, 0); cpu_window(P1, F1, U1); call(S['OCC_hyb_slot_arm']); SV = r(S['OCC_hs_tab']); end_frame()
desc0(P2, F2, U2); st_clear(); w(USER + 0x44, BASE & 0x7FFFFFFF)
reads = [0]
code_ = mem(S['OCC_hyb_e'], 0x1800); sf = [i for i in range(len(code_) - 2) if code_[i:i + 3] == b'\x0f\xae\xf8']
def gmove(uc, addr, size, ud):                        # right after the patch store (2nd sfence): the GPU passes the word now
    reads[0] += 1; mu.mem_write(USER + 0x44, struct.pack('<I', (SV + 8) & 0x7FFFFFFF))
check('hs_fill inlined in hyb_e: sfence before and after the patch store', len(sf) >= 2, len(sf))
hg = mu.hook_add(UC_HOOK_CODE, gmove, begin=S['OCC_hyb_e'] + sf[1], end=S['OCC_hyb_e'] + sf[1])
call(S['OCC_hyb_e'], 2, 1024); mu.hook_del(hg)
check('lost race (GET passed during the patch): counted, head pass too (both points)', st('H_S_LOST') == 1 and st('H_PT_BOTH') == 1 and hp('e_head') and hp('e_slot'))
end_frame()
sv('hyb_fl', 0x01 | 0x02 | 0x08)

# ====================================================================================================================
print('==== D-STALL')
st_clear(); halo_state([10], 0, 0); frame_prev(); desc0(P2, F2, U2)
call(S['OCC_hyb_e'], 2, 1024)
w(DEV + 0x40C, BB)
p0 = r(DEV); call(S['OCC_hyb_present'], 1)
check('mode switch pending after this Present: no bind', r(DEV + 0x40C) == BB and st('H_DSTALL') == 0)
call(S['OCC_hyb_present'], 0xFFFFFFFF)
check('before Present (bb bound, no MSAA, a pass this frame): our colour target bound, counted', r(DEV + 0x40C) == S['OCC_hy_col'] and st('H_DSTALL') == 1)
call(0x1812C0, BB, Z); w(0x18F598, 0x1021); call(S['OCC_hyb_present'], 0xFFFFFFFF); w(0x18F598, 0)
check('MSAA: not bound', r(DEV + 0x40C) == BB and st('H_DSTALL') == 1)
call(0x1812C0, S['OCC_hy_col'], 0); call(S['OCC_hyb_present'], 0xFFFFFFFF)
check('another target already bound: nothing', st('H_DSTALL') == 1)
call(0x1812C0, BB, Z); end_frame(); call(S['OCC_hyb_present'], 0xFFFFFFFF)
check('no pass this frame: nothing', r(DEV + 0x40C) == BB and st('H_DSTALL') == 1)
# ordering: D3D's deferred stall bit (Present with our target bound) -> pushed at window begin's bb bind, after our pass
frame_prev(); desc0(P2, F2, U2); call(0x1812C0, S['OCC_hy_col'], 0)
w(DEV + 0xC, r(DEV + 0xC) | 0x100)
p0 = r(DEV); call(S['OCC_hyb_e'], 2, 1024); call(0x1812C0, BB, Z)
nvo = NV(); nvo.feed(wordwalk(p0, r(DEV))[0])
kinds = [k_ for k_, a in nvo.order]
check("D-STALL order: the depth pass's fence comes before D3D's FLIP_STALL (0x130) at the back-buffer bind",
      'flipstall' in kinds and 'report' in kinds and kinds.index('report') < kinds.index('flipstall'), kinds)
check('  ... and our pass did not push one itself (the stall only at the bb bind)', kinds.count('flipstall') == 1)
end_frame()

# ====================================================================================================================
print('==== asm thunks')
seen = []
def hk_e(uc, addr, size, ud): esp = uc.reg_read(UC_X86_REG_ESP); seen.append(('e', r(esp + 4), r(esp + 8)))
he = mu.hook_add(UC_HOOK_CODE, hk_e, begin=S['OCC_hyb_e'], end=S['OCC_hyb_e'])
RW = []
def rw_stub(uc, addr, size, ud):
    esp = uc.reg_read(UC_X86_REG_ESP); RW.append((r(esp + 4), r(esp + 8))); uc.reg_write(UC_X86_REG_ESP, esp + 4 + 24); uc.reg_write(UC_X86_REG_EIP, r(esp))
hr = mu.hook_add(UC_HOOK_CODE, rw_stub, begin=0x5DBC0, end=0x5DBC0)
w(S['g_gcal'], 1100)
if 't0d_rw' in S:
    call(S['t0d_rw'], 0x2E3A40, 2, 0, 0, 0, 0)
    check('t0d_rw (CALL render_windows @0xBCCC9): hyb_e(count 2, g_gcal) first, then render_windows with its stack intact',
          seen[:1] == [('e', 2, 1100)] and RW == [(0x2E3A40, 2)], (seen, RW))
mu.hook_del(he); mu.hook_del(hr)
order = []
for nm in ('OCC_hyb_collect', 'OCC_hyb_verify', 'OCC_occ_scen_raster'):
    mu.hook_add(UC_HOOK_CODE, (lambda n: lambda uc, a, s_, u: order.append(n))(nm), begin=S[nm], end=S[nm])
def walk_stub(uc, addr, size, ud):
    esp = uc.reg_read(UC_X86_REG_ESP); order.append('walk'); uc.reg_write(UC_X86_REG_ESP, esp + 4 + 20); uc.reg_write(UC_X86_REG_EIP, r(esp))
mu.hook_add(UC_HOOK_CODE, walk_stub, begin=0x54010, end=0x54010)
sv('gov_occ_path', 1); sv('occ_valid', 1)
call(S['occ_depth'])
check('occ_depth (hybrid frame): collect -> walk (0x54010) -> scenery + hi-Z -> verify', order == ['OCC_hyb_collect', 'walk', 'OCC_occ_scen_raster', 'OCC_hyb_verify'], order)
order.clear(); sv('gov_occ_path', 0); call(S['occ_depth'])
check('occ_depth (CPU frame): the walk + scenery only', order == ['walk', 'OCC_occ_scen_raster'], order)
import hw as _hw                                     # tools/hw.py's decoder on this build's layout
_rd = lambda sym, n: struct.unpack('<%dI' % n, mem(S['OCC_' + sym], 4 * n))
dec = _hw.hyb_decode(_rd)
check('tools/hw.py hyb_decode: 70 words, fields at the C offsets (ready / late / pt_head / dstall)', sum(c for _, c in _hw.HYB_ST) == 70 and
      (dec['ready'], dec['late'], dec['pt_head'], dec['dstall']) == (st('H_READY'), st('H_LATE'), st('H_PT_HEAD'), st('H_DSTALL')) and len(dec['last_frames']) == 32)
sv('hyb_on', 0)
print('ALL OK' if not fails else 'FAILURES: %d' % len(fails))
sys.exit(0)
