#!/usr/bin/env python3
"""test_occ_sqrt.py - #292 (#218 S1): the culler's node-bound radius occ_node_r (src/helpers.h, the very function occ_objects.c calls) against a double-precision sqrt.
The real header is compiled with gcc (no stub, no copy): over tiny / denormal-adjacent / huge / random squared distances the result is never below the exact root of the float d
(no false cull: bounds only grow), the overshoot stays within 1e-6 relative, d < 1e-6 gives exactly 0, and a NaN does not become a number. Plain unittest."""
import shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
C = r'''
#include <stdio.h>
#include <math.h>
#include <string.h>
#include <stdlib.h>
typedef unsigned char u8; typedef unsigned short u16; typedef unsigned int u32; typedef int s32;
#include "helpers.h"
static float f_of(u32 b) { float f; memcpy(&f, &b, 4); return f; }
int main(void)
{
    long n = 0, below = 0, zero_bad = 0, nan_bad = 0; double worst_over = 0, worst_under = 0; u32 s = 12345u, b;
    for (long i = 0; i < 30000000L; i++) {
        float d;
        if (i < 2000) d = f_of((u32)i);                             /* denormals, smallest normals */
        else if (i < 4000) d = f_of(0x7F7FFFFFu - (u32)(i - 2000));  /* up to FLT_MAX */
        else if (i < 6000) d = f_of(0x358637BDu + (u32)(i - 4000) * 1000u); /* around 1e-6 */
        else { s = s * 1664525u + 1013904223u; b = s >> 1; s = s * 1664525u + 1013904223u; d = f_of(((b & 0x7F800000u) % 0x40000000u + 0x20000000u) & 0x7F800000u | (s & 0x7FFFFFu)); } /* wide exponent range */
        if (!(d >= 0.0f)) continue;
        float r = occ_node_r(d);
        double t = sqrt((double)d);
        n++;
        if (d < 1e-6f) { if (r != 0.0f) zero_bad++; continue; }
        if (!((double)r >= t)) { below++; if (t - r > worst_under) worst_under = t - r; }
        else if ((r - t) / t > worst_over) worst_over = (r - t) / t;
    }
    { float z = occ_node_r(f_of(0x7FC00000u)); if (z == z) nan_bad++; }
    { float z = occ_node_r(f_of(0x7F800000u)); if (!(z > 1e18f)) nan_bad++; }
    printf("n=%ld below=%ld zero_bad=%ld nan_bad=%ld worst_over=%.3e worst_under=%.3e\n", n, below, zero_bad, nan_bad, worst_over, worst_under);
    return 0;
}
'''


class OccNodeR(unittest.TestCase):
    def test_bound_vs_double_sqrt(self):
        cc = shutil.which('gcc') or shutil.which('cc')
        if not cc: self.skipTest('no C compiler on this host')
        with tempfile.TemporaryDirectory() as td:
            src, exe = Path(td) / 't.c', Path(td) / 't'
            src.write_text(C)
            r = subprocess.run([cc, '-O2', '-msse2', '-mfpmath=sse', '-I', str(ROOT / 'src'), '-o', str(exe), str(src), '-lm'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([str(exe)], capture_output=True, text=True, check=True).stdout
        print(out.strip())
        kv = dict(p.split('=') for p in out.split())
        self.assertGreater(int(kv['n']), 1000000)
        self.assertEqual(kv['below'], '0', out)          # never below the true root: no false cull
        self.assertEqual(kv['zero_bad'], '0', out)
        self.assertEqual(kv['nan_bad'], '0', out)
        self.assertLess(float(kv['worst_over']), 1e-6, out)   # the round-up is small


if __name__ == '__main__':
    unittest.main()
