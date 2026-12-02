#!/usr/bin/env python3
"""test_s293_memo.py - #293 (#218 S2): the composed-node last-key memo of src/seam_skin.c gives bit-identical node states.
The REAL sems_comp and sems_nset are cut out of the source (nothing is re-written) and compiled with a host harness that replays one recorded-style sequence of
draws twice: (A) as the firmware runs it (memo on) and (B) with the memo key broken before every call (memo off, every node composed). After every draw the return value, the
node count and all 64 sems_nd entries (K, cam, hi, lo) must be bit-identical (memcmp). The sequence mixes: the same block and window repeated with different masks (hits), a
new window (R or cam only), a new block, a new frame generation with the SAME block address and different content (the two sem_frames slots reuse addresses), a block whose node fails
sems_comp (scale 0, a huge camera offset) in the middle of a mask, a node index past the record's node count, and parts with and without a bind sphere. Also: hits really happen
(count of sems_comp calls with the memo on is below the count with it off) and the key covers exactly sems_comp's inputs. Needs gcc (WSL). Plain unittest."""
import re, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / 'src' / 'seam_skin.c').read_text(errors='replace')


def cut(name):
    m = re.search(r'^SE_NI u32 %s\(.*?\n\}\n' % name, SRC, re.S | re.M)
    assert m, name
    return m.group(0)


HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include <math.h>
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef unsigned long long u64; typedef int s32;
typedef float se_v4 __attribute__((vector_size(16)));
#define SE_NI static __attribute__((noinline))
#define SE_AI static inline __attribute__((always_inline))
#define SEM_NB 13u
#define SEMS_K2 0.0012179748f
struct se_fr { float R[4][4], cam[3]; };
static u32 sem_fgen;
SE_AI float se_dot3(const float *a, const float *b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
static float sse_sqrt(float x) { return sqrtf(x); }
SE_NI u32 se_ne32(const void *a, const void *b, u32 n) { const u32 *p = a, *q = b; while (n--) if (*p++ != *q++) return 1; return 0; }
SE_NI void se_cpy32(u32 *d, const u32 *q, u32 n) { while (n--) *d++ = *q++; }
struct sems_nd { se_v4 K[4]; float cam[3]; u32 ok; float hi, lo, pad[2]; };
static struct sems_nd nd_store[64] __attribute__((aligned(16)));
static struct sems_nd *sems_nd = nd_store;
static u32 ncomp;
/*SRC*/
static u32 lcg_s;
static u32 rnd(void) { lcg_s = lcg_s * 1664525u + 1013904223u; return lcg_s >> 8; }
static float rf(float lo, float hi) { return lo + (hi - lo) * (float)(rnd() & 0xFFFF) / 65535.0f; }
#define NB 5
#define NN 12
#define NS 4000
struct step { u32 blk, nrec, gen_bump, win; u64 m; int sph; float R[16], cam[3]; float blkdata[NN * 13]; int rewrite; };
static struct step st[NS];
static float blocks[NB][NN * 13], blocks0[NB][NN * 13];
static float wins[3][19];
static void mkblock(float *b)
{
    u32 k, j;
    for (k = 0; k < NN; k++) {
        float *m = b + 13u * k; float s = rf(0.5f, 2.0f);
        for (j = 0; j < 12; j++) m[j] = rf(-2.0f, 2.0f);
        m[12] = s; if (rnd() % 150 == 0) m[12] = 0.0f; else if (rnd() % 190 == 0) m[12] = 1e5f;
        if (rnd() % 210 == 0) m[3] = 1e30f;   /* a camera offset the divide cannot take: fails in sems_comp */
    }
}
static void run(int memo_on, u32 *out, u32 *ncalls)
{
    u32 i, k;
    memcpy(blocks, blocks0, sizeof blocks); memset(nd_store, 0, sizeof nd_store); memset(&sems_mk, 0, sizeof sems_mk); sem_fgen = 1; ncomp = 0;
    for (i = 0; i < NS; i++) {
        struct se_fr f; float bs[4]; u32 n = 0xDEADu, r;
        struct step *s = &st[i];
        if (s->gen_bump) sem_fgen++;
        if (s->rewrite) memcpy(blocks[s->blk], s->blkdata, sizeof blocks[0]);
        memcpy(f.R, s->R, 64); memcpy(f.cam, s->cam, 12);
        bs[0] = s->cam[0] * 0.5f; bs[1] = 1.0f; bs[2] = -2.0f; bs[3] = s->sph ? 0.75f : 0.0f;
        if (!memo_on) sems_mk.gen = 0xFFFFFFFFu;
        r = sems_nset(blocks[s->blk], s->nrec, s->m, &f, bs, &n);
        out[i * 2] = r; out[i * 2 + 1] = r ? n : 0;
        memcpy(out + 2u * NS + (size_t)i * (sizeof nd_store / 4u), nd_store, sizeof nd_store);
    }
    *ncalls = ncomp;
}
int main(void)
{
    static u32 oa[2u * NS + NS * (sizeof nd_store / 4u)], ob[2u * NS + NS * (sizeof nd_store / 4u)];
    u32 i, k, ca, cb, bad = 0, fails = 0;
    lcg_s = 12345u;
    for (i = 0; i < NB; i++) mkblock(blocks[i]);
    for (i = 0; i < 3; i++) { for (k = 0; k < 19; k++) wins[i][k] = rf(-3.0f, 3.0f); }
    {   /* the recorded-style sequence */
        u32 blk = 0, win = 0, nrec = NN; float cam[3];
        for (i = 0; i < NS; i++) {
            struct step *s = &st[i]; u32 r = rnd() % 100;
            s->gen_bump = 0; s->rewrite = 0;
            if (r < 8) { blk = rnd() % NB; }
            else if (r < 14) { win = rnd() % 3; }
            else if (r < 18) { s->gen_bump = 1; blk = rnd() % NB; mkblock(s->blkdata); s->rewrite = 1; }
            else if (r < 21) { wins[win][(rnd() & 1u) ? 16 + rnd() % 3 : rnd() % 16] += 0.25f; }
            if (r >= 21 && r < 24) nrec = 4 + rnd() % 9; else if (r < 8) nrec = NN;
            s->blk = blk; s->nrec = nrec; s->win = win; memcpy(s->R, wins[win], 64); memcpy(cam, wins[win] + 16, 12); memcpy(s->cam, cam, 12);
            s->sph = rnd() & 1;
            s->m = 0; for (k = 0; k < 1u + rnd() % 5; k++) s->m |= 1ull << (rnd() % 14);
            if (s->rewrite) { /* the content goes in at this step */ }
        }
    }
    memcpy(blocks0, blocks, sizeof blocks);
    run(1, oa, &ca); run(0, ob, &cb);
    for (i = 0; i < NS; i++) {
        if (memcmp(oa + 2u * i, ob + 2u * i, 8)) { bad++; printf("ret/count differ at step %u\n", i); }
        if (memcmp(oa + 2u * NS + (size_t)i * (sizeof nd_store / 4u), ob + 2u * NS + (size_t)i * (sizeof nd_store / 4u), sizeof nd_store)) { bad++; if (bad < 5) printf("nodes differ at step %u\n", i); }
        if (!oa[2 * i]) fails++;
    }
    printf("steps %u mismatches %u comp_on %u comp_off %u failed_draws %u\n", NS, bad, ca, cb, fails);
    return bad ? 1 : 0;
}
'''


class Memo(unittest.TestCase):
    def test_bit_identical_and_hits(self):
        body = cut('sems_comp') + '\n' + re.sub(r'(?s)^.*?(?=static struct \{ u32 blk)', '', '/*x*/\n' + re.search(r'static struct \{ u32 blk.*?\n\}\n(?=/\* one skinned record)', SRC, re.S).group(0), count=1)
        # count the sems_comp calls: wrap through a macro after the cut text
        body = body.replace('SE_NI u32 sems_comp(', 'SE_NI u32 sems_comp_real(', 1)
        body = body + ''
        pre = 'static u32 sems_comp_real(const float R[4][4], const float *cam, const float *m, float C[4][4], float *cb);\n'
        shim = '#define sems_comp(R, c, m, C, cb) (ncomp++, sems_comp_real(R, c, m, C, cb))\n'
        # the shim goes between sems_comp and sems_nset
        i = body.index('static struct { u32 blk')
        src = pre + body[:i] + shim + body[i:]
        if not shutil.which('gcc'): self.skipTest('no gcc')
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / 'h.c'; c.write_text(HARNESS.replace('/*SRC*/', src))
            r = subprocess.run(['gcc', '-O1', '-ffp-contract=off', '-msse2', '-mfpmath=sse', '-Wall', '-o', str(Path(d) / 'h'), str(c), '-lm'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = subprocess.run([str(Path(d) / 'h')], capture_output=True, text=True)
            print(r.stdout)
            self.assertEqual(r.returncode, 0, r.stdout)
            m = re.search(r'comp_on (\d+) comp_off (\d+) failed_draws (\d+)', r.stdout)
            self.assertTrue(m)
            self.assertLess(int(m.group(1)), int(m.group(2)), 'the memo never hit')
            self.assertGreater(int(m.group(3)), 0, 'no failing draw in the sequence')


if __name__ == '__main__':
    unittest.main()
