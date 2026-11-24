#!/usr/bin/env python3
"""gov10: SSE collision BSP node test (asm/52_cbsp.asm) == the stock x87 code (cbsp_sse 0) on random BSP trees.
usage: emu_cbsp.py build.xbe build.map"""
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
fails = []
def check(name, ok, info=''):
    print('  %-66s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
b = E.mem(0x88B91, 6)
check('0x88B91 -> JMP cbsp_node', b[0] == 0xE9 and 0x88B96 + struct.unpack('<i', b[1:5])[0] == S['cbsp_node'])
BSP, NODES, PLANES, LEAVES, SURF, RES, P, V = 0x80400000, 0x80410000, 0x80420000, 0x80430000, 0x80440000, 0x80450000, 0x80460000, 0x80460100
calls = []
def leafhit(a):
    leaf = E.mu.reg_read(UC_X86_REG_ECX)
    calls.append((leaf, a[1]))
    return (leaf * 7 + 3) % 40 if leaf % 5 == 0 else 0xFFFFFFFF
E.stubs[0x889E0] = ('leaf', 5, leafhit)
rnd = random.Random(1)
def tree(nn, nleaf):
    E.w32(BSP + 4, NODES); E.w32(BSP + 0x10, PLANES); E.w32(BSP + 0x1C, LEAVES); E.w32(BSP + 0x40, SURF)
    for i in range(nn):
        def child(): 
            r = rnd.random()
            if r < 0.45 and i + 1 < nn: return rnd.randrange(i + 1, nn)
            if r < 0.9: return 0x80000000 | rnd.randrange(nleaf)
            return 0xFFFFFFFF
        E.mu.mem_write(NODES + 12 * i, struct.pack('<III', rnd.randrange(nn), child(), child()))
    for i in range(nn):
        n = [rnd.gauss(0, 1) for _ in range(3)]
        if rnd.random() < 0.3: n = [0, 0, 1] if rnd.random() < .5 else [1, 0, 0]       # axis planes: exact boundaries
        l = sum(x * x for x in n) ** 0.5 or 1
        E.mu.mem_write(PLANES + 16 * i, struct.pack('<4f', n[0] / l, n[1] / l, n[2] / l, rnd.choice([0.0, 1.0, rnd.uniform(-20, 20)])))
    for i in range(nleaf): E.mu.mem_write(LEAVES + 8 * i, struct.pack('<II', rnd.randrange(4), 0))
    for i in range(40): E.mu.mem_write(SURF + 12 * i, struct.pack('<III', 1000 + i, 0, rnd.randrange(16)))
def run(sse, flags, p, v, mx):
    E.w32(S['OCC_cbsp_sse'], sse); calls.clear()
    E.mu.mem_write(RES, b'\xA5' * 0x440); E.mu.mem_write(P, struct.pack('<3f', *p)); E.mu.mem_write(V, struct.pack('<3f', *v))
    E.call(0x88E90, eax=flags, edx=BSP, ecx=RES, args=(0x100, 0x80460200, P, V, struct.unpack('<I', struct.pack('<f', mx))[0]))
    return E.mu.reg_read(UC_X86_REG_EAX) & 0xFF, E.mem(RES, 0x440), list(calls)
def suite(tag, pc):
  global bad, n, hits, nleafcalls
  bad = 0; n = 0; hits = 0; nleafcalls = 0; ulp = 0
  rnd.seed(1)
  for t in range(60):
    tree(rnd.randrange(3, 60), 25)
    for k in range(60):
        E.mu.reg_write(UC_X86_REG_FPCW, pc)
        p = [rnd.choice([0.0, 1.0, rnd.uniform(-30, 30)]) for _ in range(3)]
        v = [rnd.choice([0.0, rnd.uniform(-60, 60)]) for _ in range(3)]
        flags = rnd.randrange(8); mx = rnd.choice([1.0, 0.5, 3.0e38])
        a = run(0, flags, p, v, mx); b = run(1, flags, p, v, mx)
        n += 1; hits += a[0]; nleafcalls += len(a[2])
        if a != b:
            fa, fb = struct.unpack('<i', a[1][:4])[0], struct.unpack('<i', b[1][:4])[0]
            if a[0] == b[0] and a[2] == b[2] and a[1][4:] == b[1][4:] and abs(fa - fb) <= 4: ulp += 1
            else:
                bad += 1
                if bad < 4: print('    mismatch', t, k, a[0], b[0], a[2][:6], b[2][:6], a[1][:24].hex(), b[1][:24].hex())
  return bad, ulp
for tag, pc, need_exact in (('x87 single precision (PC 24)', 0x007F, True), ('x87 extended precision (PC 64)', 0x037F, False)):
    bad, ulp = suite(tag, pc)
    if need_exact: check('%s: %d rays: bit-identical (%d hits, %d leaf calls)' % (tag, n, hits, nleafcalls), bad == 0 and ulp == 0 and hits > 50, bad)
    else: print('  (info) %s: %d rays, %d differ only in the last bits of the fraction, %d take another branch at an exact plane boundary' % (tag, n, ulp, bad))
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
if 'cbsp_sph' in S:
    print('== sphere descent (0x87EA0 via 0x88110): SSE == stock (leaves recorded in the result list)')
    b = E.mem(0x87EAD, 5)
    check('0x87EAD -> JMP cbsp_sph', b[0] == 0xE9 and 0x87EB2 + struct.unpack('<i', b[1:5])[0] == S['cbsp_sph'])
    RES2, C = 0x80480000, 0x80470100
    def run2(sse, c, r):
        E.w32(S['OCC_cbsp_sse'], sse); E.mu.mem_write(RES2, b'\xA5' * 0x1000); E.mu.mem_write(C, struct.pack('<3f', *c))
        E.mu.reg_write(UC_X86_REG_ESI, RES2)
        E.call(0x88110, eax=BSP, ecx=0, edx=0, args=(C, struct.unpack('<I', struct.pack('<f', r))[0]))
        n = E.r32(RES2 + 0xC0C)
        return E.mu.reg_read(UC_X86_REG_EAX) & 0xFF, n, E.mem(RES2 + 0xC10, 4 * min(n, 0x100))
    for pc, tag in ((0x007F, 'x87 single precision'), (0x037F, 'x87 extended precision')):
        rnd.seed(3); bad = 0; n = 0; tot = 0
        for t in range(60):
            tree(rnd.randrange(3, 60), 25)
            for i in range(25): E.mu.mem_write(LEAVES + 8 * i, struct.pack('<HHI', 0, 0, 0))   # leaves without 2D BSPs
            for k in range(50):
                E.mu.reg_write(UC_X86_REG_FPCW, pc)
                c = [rnd.choice([0.0, 1.0, rnd.uniform(-30, 30)]) for _ in range(3)]; r = rnd.choice([0.0, 0.5, 1.0, rnd.uniform(0, 8)])
                a2 = run2(0, c, r); b2 = run2(1, c, r); n += 1; tot += a2[1]
                if a2 != b2:
                    bad += 1
                    if bad < 3: print('    mismatch', t, k, a2[1], b2[1])
        if pc == 0x007F: check('%s: %d spheres, identical leaf lists (%d leaves)' % (tag, n, tot), bad == 0 and tot > 3000, bad)
        else: print('  (info) %s: %d spheres, %d differ at an exact plane boundary' % (tag, n, bad))
    E.w32(S['OCC_cbsp_sse'], 1)
if 'OCC_cbsp_selftest' in S:
    print('== telem: on-console self-test routine (cbsp_selftest) in the emulator')
    tree(40, 25)
    for i in range(25): E.mu.mem_write(LEAVES + 8 * i, struct.pack('<HHI', 0, 0, 0))
    E.w32(0x39BE54, BSP); E.w32(0x27824C, 0x80460300); E.mu.mem_write(0x1F845C, b'\0\0')
    E.mu.mem_write(0x2FC6C8, struct.pack('<3f', 0, 0, 0)); E.mu.reg_write(UC_X86_REG_FPCW, 0x007F)
    E.w32(0x2F8CA0, 0x80470000); E.mu.mem_write(0x80470000, bytes([1, 1, 0]))
    for k in ('cbsp_n', 'cbsp_bad_ret', 'cbsp_bad_frac', 'cbsp_bad_other', 'cbsp_err'): E.w32(S['OCC_' + k], 0)
    E.call(S['OCC_cbsp_selftest'], args=(100,))
    r = [E.r32(S['OCC_' + k]) for k in ('cbsp_n', 'cbsp_bad_ret', 'cbsp_bad_frac', 'cbsp_bad_other', 'cbsp_err')]
    check('100 rays through 0x88E90 both ways: no mismatches, stack / registers intact, cbsp_sse restored', r == [100, 0, 0, 0, 0] and E.r32(S['OCC_cbsp_sse']) == 1, r)
    if 'OCC_cbsp_sph_n' in S:
        r2 = [E.r32(S['OCC_cbsp_sph_n']), E.r32(S['OCC_cbsp_sph_bad'])]
        check('... and 100 spheres through 0x88110 both ways: no mismatches', r2 == [100, 0], r2)
    print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
