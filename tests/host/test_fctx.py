#!/usr/bin/env python3
"""test_fctx.py - #139: fc_window() (src/fctx.c, the real file) against the retired code it replaces, bit for bit: hal proj_view (src/hal/proj.c, still
the real file) and half_tan (occ_objects.c before #139, copied below verbatim apart from reading a test camera). The stock reads are
redirected (STOCK_MODEL stk_cam, FC_RD16 / FC_RD32); everything else is the product source, compiled as the console build does (SSE scalar, no FMA
contraction). Cameras: random views (many corners in front), < 4 corners in front (n < 4), a NaN corner / position, a degenerate box, the PJ_EPS and
0.0001 corner boundaries, a mirror camera, zoom ranges around the half_tan limits (0.01 / 100). Plain unittest."""
import os, shutil, subprocess, tempfile, unittest
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HARNESS = r'''
#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include <math.h>
uint16_t h16(uint32_t a);
uint32_t h32(uint32_t a);
const float *hf(uint32_t a);
#include "fctx.c"                 /* the product file under test (fc_window, fc_w) */
#include "hal/proj.c"             /* the product proj_view: the reference for pv */

static struct stock_cam G;                          /* the test camera */
static uint16_t W0, W1; static uint32_t PG, NPL, FRM;
void stk_cam(struct stock_cam *o) { *o = G; }
uint16_t h16(uint32_t a) { return a == 0x2FC6C0u ? W0 : a == 0x2FC6C2u ? W1 : a == PG + 0x24u ? (uint16_t)NPL : 0xDEADu; }
static struct { float pos[3], fwd[3], up[3]; } CAMB;
const float *hf(uint32_t a)
{
    if (a == 0x2FC6C8u) { memcpy(CAMB.pos, G.pos, 12); memcpy(CAMB.fwd, G.fwd, 12); memcpy(CAMB.up, G.up, 12); return CAMB.pos; }
    return &G.frv[0][0];
}
uint32_t h32(uint32_t a) { return a == 0x2FC6C0u ? (uint32_t)W0 | (uint32_t)W1 << 16 : a == 0x2FAD20u ? PG : a == 0x1F8C70u ? FRM : 0xDEADBEEFu; }

/* half_tan of occ_objects.c before #139, verbatim (CAM_* / FR_VERTS read the test camera) */
#define CAM_POS G.pos
#define CAM_FWD G.fwd
#define CAM_UP G.up
#define FR_VERTS (&G.frv[0][0])
static float fabsf_(float a) { return a < 0.0f ? -a : a; }
static float old_half_tan(void)
{
    float f[3], u[3], rt[3], tmax = 0.0f; uint32_t k;
    for (k = 0; k < 3; k++) { f[k] = CAM_FWD[k]; u[k] = CAM_UP[k]; }
    rt[0] = f[1] * u[2] - f[2] * u[1]; rt[1] = f[2] * u[0] - f[0] * u[2]; rt[2] = f[0] * u[1] - f[1] * u[0];
    for (k = 1; k < 5; k++) {
        float a = 0.0f, b = 0.0f; uint32_t j;
        for (j = 0; j < 3; j++) { float v = FR_VERTS[3 * k + j] - CAM_POS[j]; a += v * f[j]; b += v * rt[j]; }
        if (a > 0.0001f) tmax = maxf(tmax, fabsf_(b) / a);
    }
    return (tmax > 0.01f && tmax < 100.0f) ? tmax : 0.0f;
}

static uint32_t rs = 0x1234567u;
static uint32_t rnd(void) { rs ^= rs << 13; rs ^= rs >> 17; rs ^= rs << 5; return rs; }
static float rf(float lo, float hi) { return lo + (hi - lo) * (float)(rnd() & 0xFFFFFF) / 16777216.0f; }
static int nfail, ncase, nok, nmir, nbad, nz;
static void fail(const char *w, int i) { if (nfail++ < 10) printf("FAIL case %d: %s\n", i, w); }

static void norm(float *v) { float l = sqrtf(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]); v[0] /= l; v[1] /= l; v[2] /= l; }
static void random_cam(int kind)
{
    float th = rf(0.1f, 1.6f), tv = th * rf(0.4f, 0.8f), far = rf(5.0f, 500.0f), r[3], d;
    int i, a, b;
    for (i = 0; i < 3; i++) { G.pos[i] = rf(-500, 500); G.fwd[i] = rf(-1, 1); G.up[i] = rf(-1, 1); }
    norm(G.fwd); d = G.fwd[0] * G.up[0] + G.fwd[1] * G.up[1] + G.fwd[2] * G.up[2];
    for (i = 0; i < 3; i++) G.up[i] -= d * G.fwd[i];
    norm(G.up);
    r[0] = G.fwd[1] * G.up[2] - G.fwd[2] * G.up[1]; r[1] = G.fwd[2] * G.up[0] - G.fwd[0] * G.up[2]; r[2] = G.fwd[0] * G.up[1] - G.fwd[1] * G.up[0];
    for (i = 0; i < 3; i++) G.frv[0][i] = G.pos[i];                    /* apex = the camera position */
    for (a = 0; a < 2; a++) for (b = 0; b < 2; b++)
        for (i = 0; i < 3; i++) G.frv[1 + a * 2 + b][i] = G.pos[i] + far * (G.fwd[i] + (a ? th : -th) * r[i] + (b ? tv : -tv) * G.up[i]);
    G.mirrored = 0; G.sb[0] = 0; G.sb[1] = 0; G.sb[2] = 720; G.sb[3] = 1280;
    if (kind == 1) for (i = 0; i < 4; i++) { int c = 1 + (int)(rnd() % 4); int j; for (j = 0; j < 3; j++) G.frv[c][j] = G.pos[j] - (G.frv[c][j] - G.pos[j]); if (rnd() & 1) break; }   /* corners behind: n < 4 mostly */
    if (kind == 2) G.frv[1 + rnd() % 4][rnd() % 3] = NAN;
    if (kind == 3) G.pos[rnd() % 3] = NAN;
    if (kind == 4) for (i = 1; i < 5; i++) for (a = 0; a < 3; a++) G.frv[i][a] = G.frv[1][a];          /* degenerate box */
    if (kind == 5) G.mirrored = 1;
    if (kind == 6) { G.frv[1][0] = INFINITY; }
    if (kind == 8) {                                                    /* depth right at 0.0001: > (half_tan) vs >= (proj_view) */
        for (i = 0; i < 3; i++) { G.pos[i] = 0.0f; }
        G.fwd[0] = 1; G.fwd[1] = 0; G.fwd[2] = 0; G.up[0] = 0; G.up[1] = 0; G.up[2] = 1;
        for (i = 1; i < 5; i++) { G.frv[i][0] = (rnd() & 1) ? 0.0001f : 0.00011f; G.frv[i][1] = (i & 1) ? 0.00005f : -0.00005f; G.frv[i][2] = (i & 2) ? 0.00004f : -0.00004f; }
    }
    if (kind == 9) {                                                    /* zoom: the tangent around the 0.01 / 100 limits of half_tan */
        float t = (rnd() & 1) ? 0.01f : 100.0f; t *= (rnd() & 1) ? 1.0f : (1.0f + 1e-6f * (float)(rnd() % 5));
        for (i = 0; i < 3; i++) G.pos[i] = 0.0f;
        G.fwd[0] = 1; G.fwd[1] = 0; G.fwd[2] = 0; G.up[0] = 0; G.up[1] = 0; G.up[2] = 1;
        r[0] = 0; r[1] = -1; r[2] = 0;
        for (a = 0; a < 2; a++) for (b = 0; b < 2; b++) { G.frv[1 + a * 2 + b][0] = 1.0f; G.frv[1 + a * 2 + b][1] = (a ? -t : t); G.frv[1 + a * 2 + b][2] = (b ? 0.5f : -0.5f); }
    }
}

static int same(const void *a, const void *b, size_t n) { return memcmp(a, b, n) == 0; }
static void one(int kind, int i)
{
    proj_view_t old; uint32_t oldok; float oh, nh, scr0 = fc_w.htan_scr; uint8_t pois[sizeof old];
    memset(pois, 0xA5, sizeof pois);
    ncase++;
    W0 = 0; W1 = 0; PG = 0; NPL = 0; FRM = (uint32_t)i;
    random_cam(kind);
    memcpy(&old, pois, sizeof old); oldok = proj_view(&old); oh = old_half_tan();
    memcpy(&fc_w.pv, pois, sizeof old);
    fc_window();
    nh = fc_w.htan;
    if (!same(&nh, &oh, 4)) fail("htan", i);
    if (fc_w.ok != (oldok != 0)) fail("ok", i);
    if (G.mirrored) {
        nmir++;
        if (fc_w.ok) fail("mirror ok", i);
    }
    /* #196: for every non-mirrored camera (ok or not: < 4 corners, degenerate) the basis is valid: pos/fwd/up are the camera's, right = fwd x up
     * (occ_frame reads it; it never runs for a mirrored camera) */
    if (!G.mirrored) {
        float r[3];
        if (!same(fc_w.pv.pos, G.pos, 12) || !same(fc_w.pv.fwd, G.fwd, 12) || !same(fc_w.pv.up, G.up, 12)) fail("basis pos/fwd/up", i);
        r[0] = G.fwd[1] * G.up[2] - G.fwd[2] * G.up[1]; r[1] = G.fwd[2] * G.up[0] - G.fwd[0] * G.up[2]; r[2] = G.fwd[0] * G.up[1] - G.fwd[1] * G.up[0];
        if (!same(fc_w.pv.right, r, 12)) fail("basis right", i);
    }
    if (!same(&fc_w.pv, &old, sizeof old)) fail("pv", i);
    if (oldok) nok++; else nbad++;
    if (oh == 0.0f) nz++;
    if (fc_w.frame != (uint32_t)i) fail("frame", i);
    if (fc_w.htan_scr != nh) fail("htan_scr after window 0", i);
    (void)scr0;
}

int main(void)
{
    int i, k; float keep;
    for (i = 0; i < 20000; i++) { k = (int)(rnd() % 10); one(k, i); }
    for (i = 0; i < 400; i++) one(8, 20000 + i);
    for (i = 0; i < 400; i++) one(9, 20400 + i);
    /* htan_scr: kept by a mirror window and by window 1; split flag; seq runs on */
    random_cam(0); W0 = 0; W1 = 0; PG = 0x1000; NPL = 1; fc_window(); keep = fc_w.htan_scr;
    if (fc_w.split) fail("split with 1 player", -1);
    random_cam(0); W0 = 1; W1 = 0; NPL = 2; fc_window();
    if (!same(&fc_w.htan_scr, &keep, 4) || !fc_w.split || fc_w.mirror != 1) fail("mirror window keeps htan_scr", -2);
    random_cam(0); W0 = 0; W1 = 1; fc_window();
    if (!same(&fc_w.htan_scr, &keep, 4) || fc_w.idx != 1) fail("window 1 keeps htan_scr", -3);
    PG = 0; fc_window(); if (fc_w.split) fail("no player block", -4);
    {   uint32_t s0 = fc_w.seq; fc_window(); if (fc_w.seq != s0 + 1u) fail("seq", -5); }
    printf("cases %d ok %d notok %d mirror %d htan0 %d fails %d\n", ncase, nok, nbad, nmir, nz, nfail);
    return nfail != 0;
}
'''


class FctxBitExact(unittest.TestCase):
    def test_against_old_proj_view_and_half_tan(self):
        cc = shutil.which('gcc')
        if not cc: self.skipTest('no gcc')
        with tempfile.TemporaryDirectory() as d:
            c, exe = os.path.join(d, 'h.c'), os.path.join(d, 'h')
            with open(c, 'w') as fh: fh.write(HARNESS)
            src = os.path.join(ROOT, 'src')
            args = [cc, '-O2', '-std=gnu11', '-msse2', '-mfpmath=sse', '-ffp-contract=off', '-fno-fast-math', '-DSTOCK_MODEL',
                    '-DFC_RD16=h16', '-DFC_RD32=h32', '-DFC_F=hf', '-I', src, '-I', os.path.join(src, 'hal'), c, '-o', exe, '-lm']
            r = subprocess.run(args + ['-m32'], capture_output=True, text=True)
            if r.returncode: r = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = subprocess.run([exe], capture_output=True, text=True)
            print(r.stdout)
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertIn('fails 0', r.stdout)
            n = dict(zip(r.stdout.split()[::2], r.stdout.split()[1::2]))
            for k in ('ok', 'notok', 'mirror', 'htan0'): self.assertGreater(int(n[k]), 50, k)    # every class was exercised


if __name__ == '__main__':
    unittest.main()
