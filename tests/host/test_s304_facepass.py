#!/usr/bin/env python3
"""test_s304_facepass.py - #304 (#218 B2): the four-faces-at-a-time face pass of src/seam_skin.c (sems_fpass4) gives bit-identical sem_fs / sem_fx to the one-face loop it replaced.
The REAL sem_fd (seam_model.c) and sems_fcls / sems_fpass4 (seam_skin.c) are cut out of the source and compiled with gcc next to a verbatim copy of the old loop (REF below).
Random faces (all 16-bit normals, planes d, dominant bytes incl. > 63 that the pass masks), random node cameras and margin bounds including exact ties (q == hi, q == lo,
s == 0, hi == lo), part sizes 0..40 (every tail length) and 1000, four array alignments; fs compared bit for bit (memcmp), fx byte for byte, and nothing past the part is written.
Needs gcc (WSL). Plain unittest."""
import re, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SK = (ROOT / 'src' / 'seam_skin.c').read_text(errors='replace')
MD = (ROOT / 'src' / 'seam_model.c').read_text(errors='replace')


def cut(src, head):
    m = re.search(r'^%s.*?\n\}\n' % re.escape(head), src, re.S | re.M)
    assert m, head
    return m.group(0)


REF = r'''
static void ref_pass(u32 nf, const struct sem_f *F)
{
    u32 x;
    for (x = 0; x < nf; x++) {
        const struct sems_nd *nd = sems_nd + (F[x].dom & 63u); float s, q;
        if (!SE_NOPF && !(x & 1u)) __builtin_prefetch(&F[x + 12u]);
        s = sem_fd(&F[x], nd->cam); q = s * s;
        sem_fs[x] = s;
        sem_fx[x] = (u8)(q > nd->hi ? (s > 0.0f ? SEMS_FX_F : SEMS_FX_B) : q > nd->lo ? SEMS_FX_AMB : 0u);
    }
}
'''

HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef short s16;
#define SE_NI static __attribute__((noinline))
#define SE_AI static inline __attribute__((always_inline))
#define SE_NOPF 0
#define SEMS_FX_F 8u
#define SEMS_FX_B 16u
#define SEMS_FX_AMB 32u
struct sem_f { s16 n[3]; u8 dom, fl; float d; };
struct sems_nd { float K[16]; float cam[3]; u32 ok; float hi, lo, pad[2]; };
static struct sems_nd nd_store[64]; static struct sems_nd *sems_nd = nd_store;
static float *sem_fs; static u8 *sem_fx;
/*SRC*/
static u32 s_ = 99u;
static u32 rnd(void) { s_ = s_ * 1664525u + 1013904223u; return s_ >> 8; }
static float rf(float lo, float hi) { return lo + (hi - lo) * (float)(rnd() & 0xFFFF) / 65535.0f; }
int main(void)
{
    static struct sem_f F[1100]; static float fa[1100 + 8], fb[1100 + 8]; static u8 xa[1100 + 8], xb[1100 + 8];
    u32 it, i, nf, bad = 0, ties = 0;
    for (it = 0; it < 6000; it++) {
        u32 off = it & 3u;
        nf = it < 41u ? it : it < 60u ? 1000u : rnd() % 300u;
        for (i = 0; i < 64u; i++) {
            struct sems_nd *n = &nd_store[i];
            n->cam[0] = rf(-30, 30); n->cam[1] = rf(-30, 30); n->cam[2] = rf(-30, 30);
            n->hi = rf(0, 40); n->lo = n->hi * rf(0, 1);
            if (rnd() % 9 == 0) n->lo = n->hi;
            if (rnd() % 17 == 0) n->lo = 0.0f;
        }
        for (i = 0; i < nf; i++) {
            F[i].n[0] = (s16)(rnd() & 0xFFFF); F[i].n[1] = (s16)(rnd() & 0xFFFF); F[i].n[2] = (s16)(rnd() & 0xFFFF);
            F[i].dom = (u8)rnd(); F[i].fl = (u8)rnd(); F[i].d = rf(-20, 20);
            if (rnd() % 11 == 0) { F[i].n[0] = F[i].n[1] = F[i].n[2] = 0; F[i].d = 0.0f; }   /* s == 0 */
        }
        memset(fa, 0xA5, sizeof fa); memset(xa, 0x5A, sizeof xa); memset(fb, 0xA5, sizeof fb); memset(xb, 0x5A, sizeof xb);
        sem_fs = fa + off; sem_fx = xa + off; ref_pass(nf, F);
        sem_fs = fb + off; sem_fx = xb + off; sems_fpass4(nf, F);
        if (nf && (it & 1u)) {   /* an exact tie: a bound set to one face's own q, then both again */
            u32 k = rnd() % nf; struct sems_nd *n = &nd_store[F[k].dom & 63u]; float s = sem_fd(&F[k], n->cam);
            if (it & 2u) n->hi = s * s; else n->lo = s * s;
            ties++;
            sem_fs = fa + off; sem_fx = xa + off; ref_pass(nf, F);
            sem_fs = fb + off; sem_fx = xb + off; sems_fpass4(nf, F);
        }
        if (memcmp(fa, fb, sizeof fa) || memcmp(xa, xb, sizeof xa)) bad++;   /* whole arrays: also nothing written outside the part */
    }
    printf("bad %u ties %u\n", bad, ties);
    return bad != 0;
}
'''


class T(unittest.TestCase):
    def test_bit_identical(self):
        src = cut(MD, 'SE_AI float sem_fd(') + cut(SK, 'SE_AI u32 sems_fcls(') + cut(SK, 'SE_AI void sems_fpass4(') + REF
        code = HARNESS.replace('/*SRC*/', src)
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / 'h.c'; c.write_text(code)
            for opt in ('-O0', '-O2'):
                subprocess.run(['gcc', '-m64', opt, '-ffp-contract=off', '-o', str(Path(d) / 'h'), str(c)], check=True)
                r = subprocess.run([str(Path(d) / 'h')], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, opt + ' ' + r.stdout + r.stderr)

    def test_not_a_stub(self):
        draw = SK.split('SE_NI u32 sems_draw(')[1]
        self.assertIn('sems_fpass4(p->nf, F);', draw)          # sems_draw runs the function the test compiles
        self.assertNotIn('sem_fx[x] = (u8)(q > nd->hi', draw.split('S304_END')[0])   # and keeps no second copy of the old loop


if __name__ == '__main__':
    unittest.main()
