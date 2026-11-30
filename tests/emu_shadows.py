#!/usr/bin/env python3
"""task 201: the shadow module in C (src/features/shadows.c + src/hal/proj.c / scis.c / rt.c, L0 thunks src/stock/thunks_shadows.asm)
on the real build, every flavour. Equivalence (docs/modules/shadows.md section 7) against the RECORDED old module (44_shadows.asm,
task/197b-repro build v2.16-g197h, shd_fix 0 = its default), committed as tests/fixtures/shadows_old_g197h.json, so the gate does not
need that branch. One synthetic scene per case: the stock walk 0x54430 is replaced by a driver (nasm, at 0x54430) that calls the
module's blur / texture-select / receiver-draw entries like the stock callback 0x6AB50 does (blur + texsel once, then the draws), and
switches D3D from the 128x128 RT 2 to the 1280x720 window target before the draws (as 0x6B01E does; its SetViewport resets the scissor).
Checks: the draws reaching 0x7A3D0 (EAX + args) EXACTLY equal the old ones; every blur the old module skipped is skipped (D2 may skip
more: intended difference #2); texture index 2 iff the blur was skipped; no scissor call at all (ship state SHD_RCV_SCIS 0); TELEM: the
hal/scis live check counts no SET / EXC; register / xmm preservation of the thunks; the patch rows; per-hook instruction counts (B5).
usage: emu_shadows.py build.xbe build.map
       emu_shadows.py --record OLD.xbe OLD.map     (re-record the fixture from the old module)"""
import sys, struct, os, json, math, random, subprocess, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
import re as _re
HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, 'fixtures', 'shadows_old_g197h.json')
RECORD = sys.argv[1] == '--record'
XBE, MAP = sys.argv[2:4] if RECORD else sys.argv[1:3]
E = Emu(XBE, MAP); S = E.S
for _l in open(os.path.splitext(MAP)[0] + '.syms'):
    _m = _re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
OLD = 'shd_wrap' in S
NEW = 'shd_t_walk' in S
TEL = 'OCC_scis_verify' in S
if not (OLD or NEW): print('neither the old nor the new shadow module in this build'); print('FAILED: no module'); sys.exit(1)
E.call(S['apply_static_patches'])
fails = []
def check(name, ok, info=''):
    print('  %-90s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
f = lambda *v: struct.pack('<%df' % len(v), *v)
DEV, RT2, SHD, _, VBO, DESC, IB, IDX, TAB, REC = [0x80E00000 + i * 0x10000 for i in range(10)]
VB = 0x80F00000                                      # (1 MB: the 1024-triangle draw is 3072 x stride bytes)
LIST, FIRST0 = 3, 0
calls = {'scis': 0, 'blur': 0, 'draws': []}
def vp_set(x, y, w, h): E.mu.mem_write(DEV + 0xB00, struct.pack('<4I2f', x, y, w, h, 0.0, 1.0))
def scissors(a):                                     # D3D SetScissors as stored (0x181D50): count 0 = ONE rect = the viewport
    n, ex, p = a; calls['scis'] += 1
    if n == 0:
        x, y, w, h = struct.unpack('<4I', E.mem(DEV + 0xB00, 16)); rects = struct.pack('<4i', x, y, x + w, y + h); n = 1
    else: rects = E.mem(p, 16 * n)
    E.mu.mem_write(DEV + 0x227C, rects); E.w32(DEV + 0x22FC, n); E.w32(DEV + 0x2300, ex); return 0
E.stubs[0x181D50] = ('SetScissors', 3, scissors)
E.stubs[0x6A630] = ('blur', 0, lambda a: calls.__setitem__('blur', calls['blur'] + 1) or 0)
def draw(a):
    calls['draws'].append([E.mu.reg_read(UC_X86_REG_EAX)] + list(a)); return 0
E.stubs[0x7A3D0] = ('rdraw', 3, draw)
th = math.tan(math.radians(35)); tv = th * 720 / 1280
def scene():
    E.w32(0x192390, DEV)
    E.mu.mem_write(0x2FC6C8, f(0, 0, 0, 1, 0, 0, 0, 0, 1)); E.mu.mem_write(0x2FC6EC, b'\0')
    E.mu.mem_write(0x2FC7FC, b''.join(f(*p) for p in [(0, 0, 0)] + [(10, a * 10 * th, b * 10 * tv) for a in (-1, 1) for b in (-1, 1)]))
    E.mu.mem_write(0x2FC6F4, struct.pack('<4h', 0, 0, 720, 1280))           # window screen bounds y0 x0 y1 x1
    E.w32(DEV + 0x2168 + 0x10, 1279 | 719 << 12)                           # logical back buffer 1280x720
    E.w32(RT2 + 0x10, 127 | 127 << 12)                                     # RT 2 128x128 (as a linear size word)
    E.w32(IB + 4, IDX); E.w32(0x27FBB0, IB); E.w32(0x27CBA8 + LIST * 12, 0)
    E.w32(VBO + 4, VB & 0x7FFFFFFF); E.w32(DESC + 0x10, VBO)
def rt2_bound():                                     # the caster target RT 2 as 0x6AAD2 leaves it: viewport 128x128, scissor = viewport
    E.w32(DEV + 0x40C, RT2); vp_set(0, 0, 128, 128)
    E.mu.mem_write(DEV + 0x227C, struct.pack('<4i', 0, 0, 128, 128)); E.w32(DEV + 0x22FC, 1)
if OLD:
    E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\x7f'); E.call(S['popts_update'])
    if 'shd_fix' in S: E.mu.mem_write(S['shd_fix'], b'\0')
ENT = (S['st_blur'], S['shd_texsel'], S['st_rdraw'], S['shd_wrap']) if OLD else (S['shd_t_blur'], S['shd_t_texsel'], S['shd_t_rdraw'], S['shd_t_walk'])
DRV = '''BITS 32
ORG 0x54430
    pushad
    call    0x%x
    xor     eax, eax
    call    0x%x
    mov     [0x%x], ecx
    mov     dword [0x%x], 0x%x                ; window target bound (0x6B01E): rt = back buffer, viewport 1280x720, scissor reset
    mov     dword [0x%x], 0
    mov     dword [0x%x], 0
    mov     dword [0x%x], 1280
    mov     dword [0x%x], 720
    mov     dword [0x%x], 1
    mov     dword [0x%x], 0
    mov     dword [0x%x], 0
    mov     dword [0x%x], 1280
    mov     dword [0x%x], 720
    mov     esi, 0x%x
.l: mov     eax, [esi]
    cmp     eax, 0xFFFFFFFF
    je      .d
    push    dword [esi + 12]
    push    dword [esi + 8]
    push    dword [esi + 4]
    call    0x%x
    add     esi, 16
    jmp     .l
.d: popad
    ret     8
''' % (ENT[0], ENT[1], REC, DEV + 0x40C, DEV + 0x2150, DEV + 0xB00, DEV + 0xB04, DEV + 0xB08, DEV + 0xB0C, DEV + 0x22FC,
       DEV + 0x227C, DEV + 0x2280, DEV + 0x2284, DEV + 0x2288, TAB, ENT[2])
with tempfile.TemporaryDirectory() as td:
    open(os.path.join(td, 'd.asm'), 'w').write(DRV)
    subprocess.check_call(['nasm', '-f', 'bin', '-o', os.path.join(td, 'd.bin'), os.path.join(td, 'd.asm')])
    E.mu.mem_write(0x54430, open(os.path.join(td, 'd.bin'), 'rb').read())
TYPE = next(t for t in range(12) if struct.unpack('<h', E.mem(0x1E0AB4 + 2 * t, 2))[0] >= 12)
STRIDE = struct.unpack('<h', E.mem(0x1E0AB4 + 2 * TYPE, 2))[0]

# ---- the recorded inputs (deterministic: seed 201)
def rot(rng):
    a, b, c = [rng.uniform(-math.pi, math.pi) for _ in range(3)]
    ca, sa, cb, sb, cc, sc = math.cos(a), math.sin(a), math.cos(b), math.sin(b), math.cos(c), math.sin(c)
    return [[cb * cc, cb * sc, -sb], [sa * sb * cc - ca * sc, sa * sb * sc + ca * cc, sa * cb], [ca * sb * cc + sa * sc, ca * sb * sc - sa * cc, ca * cb]]
def gen_cases():
    rng = random.Random(201); cases = []
    kinds = ['front'] * 24 + ['far'] * 6 + ['near'] * 6 + ['straddle'] * 6 + ['behind'] * 4 + ['around'] * 4 + ['side'] * 6 + ['degenerate'] * 2
    for i, k in enumerate(kinds):
        r = {'front': rng.uniform(0.3, 2.5), 'far': rng.uniform(0.3, 1.5), 'near': rng.uniform(0.5, 2.0), 'straddle': rng.uniform(1, 3),
             'behind': rng.uniform(0.5, 2), 'around': rng.uniform(2, 4), 'side': rng.uniform(0.5, 2), 'degenerate': 0.0}[k]
        x = {'front': rng.uniform(4, 30), 'far': rng.uniform(40, 120), 'near': rng.uniform(1.5, 4), 'straddle': rng.uniform(-0.5, 0.8),
             'behind': rng.uniform(-30, -3), 'around': 0.2, 'side': rng.uniform(5, 20), 'degenerate': 10.0}[k]
        y = rng.uniform(-0.4, 0.4) * x if k != 'side' else rng.choice((-1, 1)) * x * th * rng.uniform(0.9, 1.3)
        z = rng.uniform(-0.3, 0.3) * abs(x)
        u, v, w = rot(rng)
        c = (x, y, z)
        tris = []
        def P(a, b, cc): return [c[j] + u[j] * a * r + v[j] * b * r + w[j] * cc * r for j in range(3)]
        mode = rng.choice(['in', 'out', 'mixed', 'edge'])
        for t in range(rng.randint(1, 12)):
            if mode == 'in' or (mode == 'mixed' and t % 2 == 0):
                a0, b0, c0 = rng.uniform(-0.9, 0.9), rng.uniform(-0.9, 0.9), rng.uniform(-0.4, 3.5)
            elif mode == 'edge':
                a0, b0, c0 = rng.choice((-1, 1)) * rng.uniform(0.95, 1.1), rng.uniform(-1, 1), rng.uniform(-0.6, 4.2)
            else:
                a0, b0, c0 = rng.choice((-1, 1)) * rng.uniform(1.6, 4), rng.uniform(-3, 3), rng.uniform(-3, 7)
            s = rng.uniform(0.05, 0.4)
            tris.append([P(a0, b0, c0), P(a0 + s, b0, c0), P(a0, b0 + s, c0 + s * 0.3)])
        draws = [{'n': len(tris), 'list': LIST, 'first': 0, 'desc': 'ok'}]
        if i % 7 == 0: draws.append({'n': 0, 'list': LIST, 'first': 0, 'desc': 'ok'})
        if i % 7 == 1: draws.append({'n': 1025, 'list': LIST, 'first': 0, 'desc': 'ok'})
        if i % 7 == 2: draws.append({'n': len(tris), 'list': 0xFFFFFFFF, 'first': 0, 'desc': 'ok'})
        if i % 7 == 3: draws.append({'n': len(tris), 'list': LIST, 'first': 0, 'desc': 'type12'})
        if i % 7 == 4: draws.append({'n': len(tris), 'list': LIST, 'first': 0, 'desc': 'novb'})
        if i % 7 == 5: draws.append({'n': len(tris), 'list': LIST, 'first': 0, 'desc': 'null'})
        if i % 11 == 0: draws.append({'n': 1024, 'list': LIST, 'first': 0, 'desc': 'ok', 'big': 1})
        cases.append({'kind': k, 'mode': mode, 'u': u, 'v': v, 'w': w, 'c': list(c), 'r': r, 'tris': tris, 'draws': draws,
                      'mirror': 1 if i == 5 else 0})
    return cases
D_TYPE12, D_NOVB = DESC + 0x100, DESC + 0x200
def load_case(cs):
    E.mu.mem_write(SHD + 0x10, f(*cs['u'], *cs['v'], *cs['w'], *cs['c'], cs['r']))
    E.mu.mem_write(0x2FC6EC, bytes([cs['mirror']]))
    verts = [p for t in cs['tris'] for p in t]
    big = max([d['n'] for d in cs['draws'] if d.get('big')] or [0])
    while len(verts) < 3 * big: verts += verts[:3 * big - len(verts)]
    vb = bytearray(STRIDE * len(verts))
    for i, p in enumerate(verts): vb[i * STRIDE:i * STRIDE + 12] = f(*p)
    E.mu.mem_write(VB, bytes(vb)); E.mu.mem_write(IDX, struct.pack('<%dH' % len(verts), *range(len(verts))))
    E.mu.mem_write(DESC, struct.pack('<h', TYPE)); E.mu.mem_write(D_TYPE12, struct.pack('<h', 12)); E.w32(D_TYPE12 + 0x10, VBO)
    E.mu.mem_write(D_NOVB, struct.pack('<h', TYPE)); E.w32(D_NOVB + 0x10, VBO + 0x100); E.w32(VBO + 0x104, 0)
    tab = b''
    for d in cs['draws']:
        desc = {'ok': DESC, 'type12': D_TYPE12, 'novb': D_NOVB, 'null': 0}[d['desc']]
        tab += struct.pack('<4I', d['n'], d['list'], d['first'], desc)
    E.mu.mem_write(TAB, tab + struct.pack('<4I', 0xFFFFFFFF, 0, 0, 0))
def run_case(cs, fill=True):
    scene(); load_case(cs); rt2_bound()
    if fill and 'OCC_fc_window' in S: E.call(S['OCC_fc_window'])      # the window context (fctx.c) the walk reads, as occ_restore_win fills it at window start
    calls.update(scis=0, blur=0, draws=[]); E.w32(REC, 0xDEAD)
    E.mu.reg_write(UC_X86_REG_EBX, SHD + 0x34)
    n0 = E.vt_n
    E.call(ENT[3], args=(0, 0), ecx=6, edx=SHD + 0x100)
    return {'blur': calls['blur'], 'tex': E.r32(REC), 'draws': calls['draws'], 'scis': calls['scis'], 'instr': E.vt_n - n0}

if RECORD:
    cases = gen_cases(); out = []
    sk0 = E.r32(S['g_shd_skipd'])
    for cs in cases: out.append(run_case(cs))
    json.dump({'build': os.path.basename(XBE), 'type': TYPE, 'stride': STRIDE, 'skipd': E.r32(S['g_shd_skipd']) - sk0, 'cases': cases,
               'old': out}, open(FIXTURE, 'w'), indent=0)
    print('recorded %d cases -> %s (old blur skipped %d, draws skipped %d)' % (len(cases), FIXTURE, sum(1 for o in out if not o['blur']),
          E.r32(S['g_shd_skipd']) - sk0))
    print('ALL OK'); sys.exit(0)

if not NEW: print('FAILED: not a build with the new shadow module'); sys.exit(1)
fx = json.load(open(FIXTURE))
check('fixture recorded with the same receiver vertex type / stride', fx['type'] == TYPE and fx['stride'] == STRIDE, '(%d / %d)' % (TYPE, STRIDE))
print('static mismatches', E.r32(S['static_patch_mismatches']))
check('static patch table applies (0 mismatches)', E.r32(S['static_patch_mismatches']) == 0)
def rel(site): return (site + 5 + struct.unpack('<i', E.mem(site + 1, 4))[0]) & 0xFFFFFFFF
for site, tgt in ((0x5B151, 'shd_t_walk'), (0x6AB70, 'shd_t_blur'), (0x6AB78, 'shd_t_texsel'), (0x6B04B, 'shd_t_rdraw')):
    check('patch row 0x%X: CALL %s' % (site, tgt), E.mem(site, 1) == b'\xe8' and rel(site) == S[tgt])
SST = ['BLUR_SKIP', 'BLUR_KEPT', 'RCV_SKIP', 'RCV_CLIP', 'RCV_PM', 'VOL_PM', 'VOL_N', 'CLIP_CYC']
def st(): return dict(zip(SST, struct.unpack('<8I', E.mem(S['OCC_shd_S'] + 32, 32))))
s0 = st()
# Blur skips the old module did NOT make, allowed by case index. EMPTY on purpose: the shipped threshold (SHD_BLUR_MAX_PX 150 window (owner 11-20 21:43; was 100)
# px) lies inside the old one on HW (5 x max side < 128 in RT 2 pixels ~ 200 x 112 window px); a new entry here needs a PM / owner
# ruling and its reason in a comment on the line.
BLUR_EXTRA_ALLOWED = {}
def table_draws(cs):                                 # every receiver draw of the case, as the stock walk issues it
    m = {'ok': DESC, 'type12': D_TYPE12, 'novb': D_NOVB, 'null': 0}
    return [[d['n'], d['list'], d['first'], m[d['desc']]] for d in cs['draws']]
def subseq(a, b): it = iter(b); return all(x in it for x in a)
all_draws = 0; old_sub = 0; extra = []; kept_old = 0; old_skips = 0; texok = 0; noscis = 0; instr = []
for i, (cs, old) in enumerate(zip(fx['cases'], fx['old'])):
    new = run_case(cs)
    all_draws += new['draws'] == table_draws(cs)
    if new['draws'] != table_draws(cs): print('    case %d (%s/%s): draws %s, stock walk %s' % (i, cs['kind'], cs['mode'], new['draws'], table_draws(cs)))
    old_sub += subseq(old['draws'], new['draws'])
    if new['blur'] == 0 and old['blur'] != 0 and i not in BLUR_EXTRA_ALLOWED: extra.append(i)
    old_skips += old['blur'] == 0; kept_old += old['blur'] == 0 and new['blur'] == 0
    texok += new['tex'] == (2 if new['blur'] == 0 else 3)
    noscis += new['scis'] == 0
    instr.append((new['instr'], old['instr'], len(old['draws'])))
N = len(fx['cases']); s1 = st()
check('ship state (SHD_RCV_SKIP 0): every receiver draw reaches 0x7A3D0 unchanged (EAX + args), as old arm shd_noR', all_draws == N, '(%d / %d)' % (all_draws, N))
check('the recorded old module\'s draws are a subsequence of ours (its %d empty-draw skips are intended difference #6)' % fx['skipd'], old_sub == N, '(%d / %d)' % (old_sub, N))
check('no blur skip the old module did not make (allow list: %d entries)' % len(BLUR_EXTRA_ALLOWED), not extra, 'extra: %s; old skips kept %d / %d' % (extra, kept_old, old_skips))
check('texture index 2 iff the blur was skipped, 3 otherwise', texok == N, '(%d / %d)' % (texok, N))
check('no D3D scissor call at all (ship state SHD_RCV_SCIS 0)', noscis == N, '(%d / %d)' % (noscis, N))
check('no receiver draw skipped, no clip work (RCV_SKIP / RCV_CLIP / CLIP_CYC unchanged)', all(s1[k] == s0[k] for k in ('RCV_SKIP', 'RCV_CLIP', 'CLIP_CYC')))
check('blur counters: skipped + kept == walks reaching the blur', (s1['BLUR_SKIP'] - s0['BLUR_SKIP']) + (s1['BLUR_KEPT'] - s0['BLUR_KEPT']) == N)
check('phase back to IDLE after the walk (no stale shadow)', E.mem(S['OCC_shd_S'], 1) == b'\0' and E.r32(S['OCC_shd_S'] + 20) == 0)
if TEL:
    ck = struct.unpack('<12I', E.mem(S['OCC_scis_C'], 48))
    check('TELEM hal/scis live check ran at every site, 0 EXC, 0 SET', all(ck[3 * k] > 0 for k in range(4)) and not any(ck[3 * k + 1] or ck[3 * k + 2] for k in range(4)), str(ck))
# outside a walk: the hooks are stock
calls.update(blur=0, draws=[])
E.call(S['shd_t_blur']); check('blur outside a shadow walk: stock blur runs', calls['blur'] == 1)
E.call(S['shd_t_texsel'], ecx=7); check('texsel outside a walk: ECX = 3', E.mu.reg_read(UC_X86_REG_ECX) == 3)
E.call(S['shd_t_rdraw'], eax=5, args=(LIST, 0, 0)); check('receiver draw outside a walk: drawn unchanged', calls['draws'] == [[5, LIST, 0, 0]])
# thunks keep the integer registers and xmm0-7 (the stock caller's state)
pat = {UC_X86_REG_EBX: 0x11111111, UC_X86_REG_ESI: 0x22222222, UC_X86_REG_EDI: 0x33333333, UC_X86_REG_EBP: 0x44444444, UC_X86_REG_EDX: 0x55555555}
XM = [UC_X86_REG_XMM0 + k for k in range(8)]
def setregs():
    for r, v in pat.items(): E.mu.reg_write(r, v)
    for k, r in enumerate(XM): E.mu.reg_write(r, 0x0102030405060708090A0B0C0D0E0F00 + k)
def regs_kept(): return all(E.mu.reg_read(r) == v for r, v in pat.items()) and all(E.mu.reg_read(r) == 0x0102030405060708090A0B0C0D0E0F00 + k for k, r in enumerate(XM))
# ESP: every site is a CALL replaced 1:1 (stdcall ret 8 / ret 0xC / plain ret), so ESP after the return = the caller's ESP before
# its pushes (E.call's 0x50F000). EFLAGS: no stock site reads flags after its CALL, but DF must be 0 (the MSVC ABI) and the walk
# thunk wraps C around the stock walk with pushfd / popfd, so its EFLAGS must come back bit for bit.
FL = 0x2 | 0x1 | 0x4 | 0x40 | 0x80 | 0x800                            # CF PF ZF SF OF set, DF 0, IF 0
def esp_ok(): return E.mu.reg_read(UC_X86_REG_ESP) == 0x50F000
def df0(): return not (E.mu.reg_read(UC_X86_REG_EFLAGS) & 0x400)
def flags_kept(): return (E.mu.reg_read(UC_X86_REG_EFLAGS) & 0xCD5) == (FL & 0xCD5)
def setfl(): E.mu.reg_write(UC_X86_REG_EFLAGS, FL)
cs = fx['cases'][0]; scene(); load_case(cs); rt2_bound()
setregs(); E.call(S['OCC_shd_walk_begin'], args=(SHD,))       # (cdecl, direct: phase WALK for the thunk checks below)
E.w32(DEV + 0x40C, DEV + 0x2150); vp_set(0, 0, 1280, 720)
setregs(); setfl(); E.call(S['shd_t_rdraw'], eax=len(cs['tris']), args=(LIST, 0, DESC))
check('shd_t_rdraw keeps EBX ESI EDI EBP EDX + xmm0-7, ESP (ret 0xC), DF 0', regs_kept() and esp_ok() and df0())
setregs(); setfl(); E.call(S['shd_t_texsel']); check('shd_t_texsel keeps EBX ESI EDI EBP EDX + xmm0-7, ESP, DF 0', regs_kept() and esp_ok() and df0())
setregs(); setfl(); E.call(S['shd_t_blur']); check('shd_t_blur keeps EBX ESI EDI EBP EDX + xmm0-7, ESP, DF 0', regs_kept() and esp_ok() and df0())
E.call(S['OCC_shd_walk_end'])
scene(); load_case(cs); rt2_bound(); setregs(); E.mu.reg_write(UC_X86_REG_EBX, SHD + 0x34); pat[UC_X86_REG_EBX] = SHD + 0x34
def patch_code(a, b): E.mu.mem_write(a, b); E.mu.ctl_remove_cache(a, a + len(b))   # (drop unicorn's translated block of the driver)
drv = E.mem(0x54430, 3); patch_code(0x54430, b'\xc2\x08\x00')        # (a flag-neutral stock walk: RET 8, so the thunk's own bracket shows)
setfl(); E.call(S['shd_t_walk'], args=(0, 0), ecx=6)
patch_code(0x54430, drv)
check('shd_t_walk keeps EBX ESI EDI EBP + xmm0-7, ESP (ret 8) and EFLAGS around the stock walk', regs_kept() and esp_ok() and flags_kept(),
      '(regs %s, ESP 0x%x, EFLAGS 0x%x)' % (regs_kept(), E.mu.reg_read(UC_X86_REG_ESP), E.mu.reg_read(UC_X86_REG_EFLAGS)))

# ---- #139 the window context (fctx.c): one fill per window and no stale read over a split-screen + mirror run (TELEM counters)
if TEL and 'OCC_fc_window' in S:
    def fcn(): return E.r32(S['OCC_fc_fills']), E.r32(S['OCC_fc_stale']), E.r32(S['OCC_fc_wnd'])
    PLB = REC + 0x1000
    E.w32(0x2FAD20, PLB); E.mu.mem_write(PLB + 0x24, struct.pack('<H', 2))                    # two local players: split screen
    E.w32(S['OCC_gov_shd_lv'], 2)                                                              # the shadow LOD reads fc_w.htan
    cs0 = fx['cases'][0]
    def gm_window(kind, idx, frame, fill=True):          # gm_wb (mm_window), 0x800E0 copies the params, occ_collect (occ_restore_win), then the consumers
        E.w32(0x1F8C70, frame); E.mu.mem_write(0x2FC6C0, struct.pack('<HH', kind, idx))
        E.call(S['OCC_mm_window'], args=(0x2FC6C0,))
        E.call(S['OCC_hy_zoomed'])                         # asks at window begin, BEFORE this window's fill
        zt = E.r32(S['OCC_hy_zoom_t'])
        scene(); load_case(cs0); rt2_bound(); E.mu.mem_write(0x2FC6EC, bytes([kind]))
        if kind: E.mu.mem_write(0x2FC7FC, b''.join(f(*q) for q in [(0, 0, 0)] + [(10, a * 10 * th * 3, b * 10 * tv * 3) for a in (-1, 1) for b in (-1, 1)]))   # a wider mirror camera
        if fill: E.call(S['OCC_occ_restore_win'])
        run_case(cs0, fill=False)                          # shd_walk_begin through the thunk
        E.call(S['OCC_shd_rank'], args=(SHD,))
        E.call(S['OCC_occ_shadow_gate'], args=(SHD, struct.unpack('<I', struct.pack('<f', 2.0))[0]))   # shd_lod_skip
        return zt
    f0, s0_, w0_ = fcn()
    zts = [gm_window(kind, idx, fr) for fr in (10, 11) for kind, idx in ((0, 0), (0, 1), (1, 0))]
    f1, s1_, w1_ = fcn()
    check('fc_window fills exactly once per window (3 windows x 2 frames: screen 0, screen 1, mirror)', (f1 - f0, w1_ - w0_) == (6, 6), '(fills +%d, windows +%d)' % (f1 - f0, w1_ - w0_))
    check('no stale fc_w read (fc_stale == 0) over the split-screen + mirror run: walk, rank and LOD all read this window\'s fill', s1_ - s0_ == 0, '(stale +%d)' % (s1_ - s0_))
    E.call(S['OCC_occ_restore'])                           # the Present call (occ_pub): restores only
    check('the Present-time occ_restore does not fill', fcn()[0] == f1)
    check('fc_w.seq is the current window serial', E.r32(S['OCC_fc_w']) == w1_, '(%d / %d)' % (E.r32(S['OCC_fc_w']), w1_))
    check('hy_zoomed reads htan_scr (the last non-mirror window 0, 700), never the wider mirror camera (2100) of the previous window', all(z == int(th * 1000) for z in zts), str(zts))
    check('split screen flag set from the player count', E.mem(S['OCC_fc_w'] + 13, 1) == b'\x01')
    gm_window(0, 0, 12, fill=False)                        # negative control: a window begins and its consumers run before any fill
    check('the stale-read counter sees a read before the window\'s fill (negative control)', fcn()[1] - s1_ >= 3, '(stale +%d)' % (fcn()[1] - s1_))
    E.w32(S['OCC_gov_shd_lv'], 0); E.w32(0x2FAD20, 0)

# ---- B5 cost: instructions per hook entry (emulator; virtual TSC = 2 x instructions), recorded inputs
hook = {'walk_begin': [], 'blur': [], 'texsel': [], 'rdraw': [], 'rdraw_skip': [], 'walk_end': []}
for cs in fx['cases']:
    scene(); load_case(cs); rt2_bound()
    n0 = E.vt_n; E.call(S['OCC_shd_walk_begin'], args=(SHD,)); hook['walk_begin'].append(E.vt_n - n0)
    calls.update(blur=0)
    n0 = E.vt_n; E.call(S['shd_t_blur']); hook['blur'].append(E.vt_n - n0 - (0 if calls['blur'] == 0 else 0))
    n0 = E.vt_n; E.call(S['shd_t_texsel']); hook['texsel'].append(E.vt_n - n0)
    E.w32(DEV + 0x40C, DEV + 0x2150); vp_set(0, 0, 1280, 720)
    tab = E.mem(TAB, 16 * len(cs['draws']))
    for k in range(len(cs['draws'])):
        n, lst, fst, dsc = struct.unpack('<4I', tab[16 * k:16 * k + 16])
        calls.update(draws=[]); n0 = E.vt_n
        E.call(S['shd_t_rdraw'], eax=n, args=(lst, fst, dsc))
        hook['rdraw' if calls['draws'] else 'rdraw_skip'].append((E.vt_n - n0, n))
    n0 = E.vt_n; E.call(S['OCC_shd_walk_end']); hook['walk_end'].append(E.vt_n - n0)
print('  B5 instructions per entry (min / mean / max over %d recorded cases; release builds have no TELEM check):' % N)
for k, v in hook.items():
    xs = [x[0] if isinstance(x, tuple) else x for x in v]
    if xs: print('    %-11s n %4d  min %6d  mean %8.1f  max %7d' % (k, len(xs), min(xs), sum(xs) / len(xs), max(xs)))
clip = [x for x in hook['rdraw'] + hook['rdraw_skip'] if 0 < x[1] <= 12]
if clip: print('    rdraw, 1..12 tris: %.1f instructions / triangle (mean; ship state = no clip)' % (sum(a for a, _ in clip) / sum(b for _, b in clip)))
big = [a for a, b in hook['rdraw'] + hook['rdraw_skip'] if b == 1024]
if big: print('    rdraw, 1024 triangles (the LSC_TMAX edge): %d instructions' % max(big))
print('  whole walk (driver + all entries) new vs old (old = g197h telem with its 197 instrumentation): mean %.0f vs %.0f instructions'
      % (sum(a for a, _, _ in instr) / N, sum(b for _, b, _ in instr) / N))
print('ALL OK' if not fails else 'FAILED: %d checks' % len(fails))
sys.exit(1 if fails else 0)
