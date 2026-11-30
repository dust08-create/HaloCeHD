#!/usr/bin/env python3
"""#174 (child of #137, D-arch-31): sse_rsqrt (rsqrtss + one Newton step) replaces 1.0f / sse_sqrt(x) at the GEAA per-element sites.
 A. emulator: the real compiled se_plane (src/seam.c: it ends in `inv = sse_rsqrt(l2); n *= inv`, one call per triangle) on random
    triangles over many decades of size. Each unit normal component is compared with n_k / sqrt(l2) computed in float64 from the
    float32 values the function itself forms (u, w, n, l2: se_dot3 order). Bound 2^-22 (+ the one 2^-24 rounding of the final multiply).
    Zero and sub-1e-12 areas still return 0 (the guard is outside the helper). The emulator's rsqrtss is not Intel's, so see B.
 B. host: the SAME sse_rsqrt text, cut out of src/helpers.h and compiled natively with gcc (real rsqrtss hardware): a sweep over every
    exponent and a dense mantissa grid, relative error vs 1/sqrt in float64 <= 2^-22 (Intel rsqrtss spec: <= 1.5 * 2^-12 before the step).
usage: emu_rsqrt.py build.xbe [build.map]"""
import sys, struct, os, re, random, math, subprocess, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
if len(sys.argv) == 2: sys.argv.append(os.path.splitext(sys.argv[1])[0] + '.map')
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)

fails = []
def check(name, ok, info=''):
    print('  %-110s %s %s' % (name, 'OK' if ok else 'FAIL', info if not ok else ''))
    if not ok: fails.append(name)
    return ok
F = lambda *v: struct.pack('<%df' % len(v), *v)
f32 = lambda x: struct.unpack('<f', struct.pack('<f', x))[0]
LIM = 2.0 ** -22

# ======================================================================================================== A
print('== A: se_plane (the real compiled function) unit normal vs n / sqrt(l2)')
E = Emu(sys.argv[1], sys.argv[2]); S = E.S; mu = E.mu
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
fn = S['OCC_se_plane']
PA_, PB_, PC_, PN_, PD_ = 0x80E40000, 0x80E40010, 0x80E40020, 0x80E40030, 0x80E40040
def plane(A, B, C):
    """run se_plane; returns (unit normal, plane d, return value)"""
    mu.mem_write(PA_, F(*A)); mu.mem_write(PB_, F(*B)); mu.mem_write(PC_, F(*C)); mu.mem_write(PN_, bytes(16)); mu.mem_write(PD_, bytes(4))
    E.call(fn, eax=PA_, edx=PB_, ecx=PC_, args=(PN_, PD_))      # regparm(3): A B C in eax edx ecx, n and pd on the stack
    return struct.unpack('<3f', E.mem(PN_, 12)), struct.unpack('<f', E.mem(PD_, 4))[0], mu.reg_read(UC_X86_REG_EAX) & 0xff

rg = random.Random(174); worst = 0.0; n_ok = 0; n_zero = 0; ex = None; bad = 0
for i in range(6000):
    sc = 10.0 ** rg.uniform(-4, 3)                                  # edge length 1e-4 .. 1e3: l2 spans ~1e-32 .. 1e24 (the guard drops the low end)
    A = [f32(rg.uniform(-1, 1) * sc) for _ in range(3)]
    B = [f32(A[k] + rg.uniform(-1, 1) * sc) for k in range(3)]
    C = [f32(A[k] + rg.uniform(-1, 1) * sc) for k in range(3)]
    u = [f32(B[k] - A[k]) for k in range(3)]; w = [f32(C[k] - A[k]) for k in range(3)]
    n = [f32(f32(u[1] * w[2]) - f32(u[2] * w[1])), f32(f32(u[2] * w[0]) - f32(u[0] * w[2])), f32(f32(u[0] * w[1]) - f32(u[1] * w[0]))]
    l2 = f32(f32(f32(n[0] * n[0]) + f32(n[1] * n[1])) + f32(n[2] * n[2]))
    nrm, pd, ok = plane(A, B, C)
    if not (l2 > f32(1e-12)):
        n_zero += 1
        if ok != 0: bad += 1; ex = ex or ('guard', A, B, C, l2)
        continue
    n_ok += 1
    if ok != 1: bad += 1; ex = ex or ('ok!=1', A, B, C, l2); continue
    for k in range(3):
        ref = n[k] / math.sqrt(l2)
        if abs(ref) < 1e-3: continue                                  # tiny components: the norm check below covers them
        e = abs(nrm[k] - ref) / abs(ref); worst = max(worst, e)
        if e > LIM + 2.0 ** -24: bad += 1; ex = ex or ('err', k, nrm[k], ref, e)
    if abs(math.sqrt(sum(x * x for x in nrm)) - 1.0) > LIM + 2.0 ** -23: bad += 1; ex = ex or ('norm', nrm)
check('%d triangles with a plane (+ %d zero / tiny area): normal within 2^-22 (+ 2^-24 final multiply) of n/sqrt(l2); worst %.3g = 2^%.2f' %
      (n_ok, n_zero, worst, math.log2(worst) if worst else -99), bad == 0, ex)
nrm, pd, z = plane((1, 2, 3), (1, 2, 3), (4, 5, 6))
check('zero-area triangle (guarded before the helper): returns 0, no inf / NaN reaches the output', z == 0)

# ======================================================================================================== B
print('== B: the real sse_rsqrt text from src/helpers.h on real rsqrtss hardware (host gcc)')
h = open(os.path.join(os.path.dirname(__file__), '..', 'src', 'helpers.h')).read()
m = re.search(r'static inline __attribute__\(\(always_inline\)\) float sse_rsqrt\(float x\)\n\{.*?\n\}', h, re.S)
check('sse_rsqrt is defined in src/helpers.h', m is not None)
if m:
    prog = '#include <stdio.h>\n#include <stdint.h>\n#include <string.h>\n#include <math.h>\n' + m.group(0) + r'''
int main(void) {
    double worst = 0; uint32_t worstbits = 0; long n = 0;
    for (uint32_t e = 1; e < 255; e++) {                       /* every normal exponent */
        for (uint32_t m = 0; m < (1u << 23); m += 61) {
            uint32_t b = (e << 23) | m; float x; memcpy(&x, &b, 4);
            double ref = 1.0 / sqrt((double)x), got = sse_rsqrt(x), er = fabs(got - ref) / ref;
            if (er > worst) { worst = er; worstbits = b; } n++;
        }
    }
    printf("%ld %.9g %08x\n", n, worst, worstbits);
    float t[] = { 1e-30f, 1e-20f, 1e-12f, 1e-6f, 1.0f, 4.0f, 1e12f, 1e30f }; double tw = 0;
    for (int i = 0; i < 8; i++) { double e = fabs((double)sse_rsqrt(t[i]) - 1.0 / sqrt((double)t[i])) * sqrt((double)t[i]); if (e > tw) tw = e; }
    printf("%.9g\n%g %g\n", tw, sse_rsqrt(0.0f), sse_rsqrt(1e-40f));
    return 0;
}
'''
    d = tempfile.mkdtemp(); c = os.path.join(d, 'r.c'); exe = os.path.join(d, 'r')
    open(c, 'w').write(prog)
    r = subprocess.run(['gcc', '-O2', '-msse', '-mfpmath=sse', '-o', exe, c, '-lm'], capture_output=True, text=True)
    check('host build of the helper', r.returncode == 0, r.stderr[:300])
    if r.returncode == 0:
        out = subprocess.run([exe], capture_output=True, text=True).stdout.split('\n')
        n_, wr, wb = out[0].split(); wr = float(wr)
        check('%s inputs over every normal exponent: relative error <= 2^-22 (worst %.3g = 2^%.2f at bits %s)' % (n_, wr, math.log2(wr), wb), wr <= LIM)
        check('guard-boundary inputs 1e-30 .. 1e30: relative error <= 2^-22 (worst %s)' % out[1], float(out[1]) <= LIM)
        print('  rsqrt(0), rsqrt(denormal 1e-40) = %s  (inf / garbage: callers guard zero)' % out[2])
print('ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails))
sys.exit(0 if not fails else 1)
