#!/usr/bin/env python3
"""seam_gen.py - task 031 (SEAM prototype stage 1): the GPU programs of src/seam.c -> src/seam_tab.h (every build flavour).
Renamed from task 028's seam2_gen.py and cut to the production programs (plan docs/modules/geaa.md 2.1).

  python3 tools/seam_gen.py            write src/seam_tab.h
  python3 tools/seam_gen.py --check    exit 1 if src/seam_tab.h is not what this generates (tests/emu_gpu.py does this too)
  python3 tools/seam_gen.py --print    to stdout

What it generates (nothing transcribed by hand):
  - LV-R (rigid / BSP lines, v0 = FLOAT3, 16 instructions; seam2 design 2.3), assembled with nv2a-vsh, ending in the standard Xbox
    epilogue; its MUL + RCC pair is taken bit for bit from Halo's own shader 0 (0x1E1468, words 5 / 6): nv2a-vsh encodes that pair
    with another ILU write field (0x1018E800 vs Halo's 0x1078E800), every other instruction round-trips exactly.
  - LV-S (task 059, skinned / first-person parts, 32 instructions, Halo's own type-5 declaration 0x1E1400: v0 FLOAT3 @0, v5 PBYTE2 @28
    = the two node bytes (node x 3), v6 NORMSHORT1 @30 = the first node's weight). The skinning is Halo's shader 10 instruction for
    instruction (MUL v6.x x node0 rows, ADD R6.x = v6.w - v6.x, MAD (1 - w) x node1 rows, DPH: the world position), so with the same
    3-row node blocks (Halo's 0x7E530 conversion of the same ctx matrices) and Halo's clip rows the clip position is Halo's own. Only
    the node addressing differs: a batch holds <= 4 nodes (n0 < n1 < n2 < n3) in arbitrary order of Halo's skeleton; the rank of a
    node byte is SGE against c57.xyz = ((3 n_i - 1.5) / 255, i = 1..3; 2.0 = no such node) summed x 3 (DP3 with c57.w = 3), an exact
    integer for ARL whatever its rounding (the PBYTE decode b / 255 needs to be right to 1.5 / 255 only; Halo's own c7.w = 255.9375
    floor-trick needs it to ~0.4%). A node byte outside the batch (a weight-0 node, 0xFF = none) lands on some block of the batch:
    finite, weight 0. Constant layout (all inside task 030's R-C free set hw 39..57, nothing restored):
      c39..c50  4 node blocks x 3 rows (Halo's row layout: s fwd / s left / s up / pos, transposed into rows)
      c51..c54  clip rows (Halo's rows; c53.w = the depth pull), c55 = (sx, -sy, ox, oy) the screen rows (x_pix w = sx x_c + ox w_c)
      c56 = the axis select: (1, sg, 0, 0) x-major / (0, 0, 1, sg) y-major -> LUT (major, minor) = R1.xy c56.xy + R1.yx c56.zw, the
            minor unit step = c56.zx;   c57 = the rank thresholds above
    Constant layout (hw slots, all inside task 030's R-C free-to-clobber set hw 39..57, the retail RE notes 2f "R-C": nothing after gm_post reads
    them, so nothing is restored; SEAM never writes hw 0..38 or 58.. (hw 58 / 59 = D3D's viewport scale / offset of the epilogue)):
      c40..c43  clip rows (Halo's own window-begin rows from the task-030 mirror; c42.w edited by the depth pull, seam2 design 3.4)
      c44, c45  LUT (major, minor) screen-pixel rows in CLIP space (x w; c45 x the probe's face sign)
      c46, c47  screen x / y pixel rows in clip space, c48 = (dx, dy) the minor-axis unit step (scene taps t1 / t2)
    The texcoord rows act on the clip position r0 (x_pix w = sx x_c + ox w_c).
  - task 114e HS (every flavour): S-HYB skinned (src/seam_hyb.c semk_*), constants c39..c51 + hw 60..183 (restored after SEAM).
  - task 100 H2 / H1 (every flavour): S-HYB's per-edge silhouette / crease test, bias class and LUT axis on the edge VB formats F2 (24 B /
    vertex) / F1 (36 B / vertex), constants c39..c50 (src/seam_hyb.c semh_node; the listing's comment below has the layout).
  - three pixel shaders (60-word D3DPIXELSHADERDEF, tools/aa_eval/rc.py encode()): P1 of seam2's submission.json (rgb = t1 beta + t2
    (1 - beta), alpha = w; 3 PROJECT2D stages); a 1-stage "texture out" shader (rgb = t0, alpha = t0.a: the alignment probe's alpha
    test on the side LUT, telem); the debug mask shader (rgb = magenta, alpha 1, no texture: seam_dbg 1, the capture mask).
"""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, 'aa_eval'))
import rc                                                                    # noqa: E402

SUB = os.path.join(ROOT, 'tests', 'data', 'aa-comp', 'r2', 'seam2', 'submission.json')
OUT = os.path.join(ROOT, 'src', 'seam_tab.h')
HW_ROWS, HW_TEX = 40, 44                                                     # seam.c SE_HW_ROWS / SE_HW_TEX (emu_gpu checks both)
HW_SN, HW_SR, HW_SA = 39, 51, 55                                             # task 059 LV-S: node blocks, clip rows, c55..c57 (screen / axis / ranks)

LVR = """DP4 R0.x, v0, c[40]
DP4 R0.y, v0, c[41]
DP4 R0.z, v0, c[42]
DP4 R0.w, v0, c[43]
DP4 oT0.x, R0, c[44]
DP4 oT0.y, R0, c[45]
MOV oT0.w, R0.w
DP4 R1.x, R0, c[46]
DP4 R1.y, R0, c[47]
MAD oT1.xy, c[48].xy, R0.w, R1.xy
MAD oT2.xy, -c[48].xy, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
LVS = """SGE R3.xyz, v5.x, c[57].xyz
DP3 R2.x, R3, c[57].w
SGE R4.xyz, v5.y, c[57].xyz
DP3 R2.y, R4, c[57].w
ARL A0, R2.x
MUL R3, v6.x, c[A0+39]
MUL R4, v6.x, c[A0+40]
MUL R5, v6.x, c[A0+41]
ARL A0, R2.y
ADD R6.x, v6.w, -v6.x
MAD R7, R6.x, c[A0+39], R3
MAD R8, R6.x, c[A0+40], R4
MAD R9, R6.x, c[A0+41], R5
DPH R10.x, v0, R7
DPH R10.y, v0, R8
DPH R10.z, v0, R9
DPH R0.x, R10, c[51]
DPH R0.y, R10, c[52]
DPH R0.z, R10, c[53]
DPH R0.w, R10, c[54]
MUL R1.xy, R0.xy, c[55].xy
MAD R1.xy, R0.w, c[55].zw, R1.xy
MUL R11.xy, R1.xy, c[56].xy
MAD oT0.xy, R1.yx, c[56].zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, c[56].zx, R0.w, R1.xy
MAD oT2.xy, -c[56].zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# task 066 item 3, the P2 probe (TELEM only; src/seam_p2.c): the S-HYB candidates' per-edge test in the vertex program, on a static edge VB.
# Constants (R-C free set): c39 = (camera in node space, keep: 0 folds every edge), c40..c43 the node's clip rows, c44 / c45 the position
# dequantisation (scale, 0) / (centre, 1), c46 = (sx, -sy, ox, oy) the screen rows, c47 the x-major axis select (1, sg, 0, 0), c48 = the
# y-major select minus c47, c49 = (0, 1, 0, 0).
# P2A (formats F1 / F0): every vertex has BOTH ends (v0 = A, .w = which end this vertex is; v1 = B, .w = crease) and the two face normals
# (v2, v3). Both vertices of a line compute the SAME mask from the same inputs (A's view vector), so a line is never half folded. The
# axis (x- / y-major: SEAM's LUT rows) is decided per edge from the two ends' pixel positions.
P2A = """MUL R2, v0, c[44]
ADD R2, R2, c[45]
MUL R3, v1, c[44]
ADD R3, R3, c[45]
ADD R4.xyz, c[39].xyz, -R2.xyz
DP3 R5.x, v2, R4
DP3 R5.y, v3, R4
MUL R5.z, R5.x, R5.y
SLT R6.x, R5.z, c[49].x
MAX R5.w, R5.x, R5.y
SGE R6.y, R5.w, c[49].x
MUL R6.y, R6.y, v1.w
MAX R6.x, R6.x, R6.y
MUL R6.x, R6.x, c[39].w
DP4 R7.x, R2, c[40]
DP4 R7.y, R2, c[41]
DP4 R7.z, R2, c[42]
DP4 R7.w, R2, c[43]
DP4 R8.x, R3, c[40]
DP4 R8.y, R3, c[41]
DP4 R8.z, R3, c[42]
DP4 R8.w, R3, c[43]
RCP R9.x, R7.w
RCP R9.y, R8.w
MUL R10.xy, R7.xy, c[46].xy
MUL R11.xy, R8.xy, c[46].xy
MUL R1.xy, R10.xy, R9.x
MAD R1.xy, -R11.xy, R9.y, R1.xy
MAX R1.xy, R1.xy, -R1.xy
SLT R1.z, R1.x, R1.y
MUL R9, R1.z, c[48]
ADD R9, R9, c[47]
ADD R8, R8, -R7
MAD R0, R8, v0.w, R7
MUL R1.xy, R0.xy, c[46].xy
MAD R1.xy, R0.w, c[46].zw, R1.xy
MUL R11.xy, R1.xy, R9.xy
MAD oT0.xy, R1.yx, R9.zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, R9.zx, R0.w, R1.xy
MAD oT2.xy, -R9.zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MUL R0, R0, R6.x
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# P2B (format F2, the lean one): a vertex has only its OWN position (v0, .w = crease) and the two face normals; the axis is the draw's
# (c47). The two ends compute the mask from their own view vectors: at the exact threshold a line can be half folded (design doc).
P2B = """MUL R2, v0, c[44]
ADD R2, R2, c[45]
ADD R4.xyz, c[39].xyz, -R2.xyz
DP3 R5.x, v2, R4
DP3 R5.y, v3, R4
MUL R5.z, R5.x, R5.y
SLT R6.x, R5.z, c[49].x
MAX R5.w, R5.x, R5.y
SGE R6.y, R5.w, c[49].x
MUL R6.y, R6.y, v0.w
MAX R6.x, R6.x, R6.y
MUL R6.x, R6.x, c[39].w
DP4 R0.x, R2, c[40]
DP4 R0.y, R2, c[41]
DP4 R0.z, R2, c[42]
DP4 R0.w, R2, c[43]
MUL R1.xy, R0.xy, c[46].xy
MAD R1.xy, R0.w, c[46].zw, R1.xy
MUL R11.xy, R1.xy, c[47].xy
MAD oT0.xy, R1.yx, c[47].zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, c[47].zx, R0.w, R1.xy
MAD oT2.xy, -c[47].zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MUL R0, R0, R6.x
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# task 100, S-HYB (the GEAA GPU hybrid path, src/seam_hyb.c; every flavour): the per-edge silhouette / crease test, the bias class (depth
# pull) and the LUT axis in the vertex program, on a static per-part edge VB in the SEAM table pool. Constants (R-C free set, all per node):
#   c39 = the camera in the node's quantisation frame ((cam - centre) / R), c40..c43 = the node's clip rows x the dequantisation (p = centre +
#   R q folded in: DPH of the quantised position gives the clip position), c44 = the range row (sil enable, crease enable, s2 offset: -1e15
#   for open edges (only face 1 counts), tangent select: 1 = open edges carry their direction in n2), c45 = (sx, -sy, ox, oy) the screen rows,
#   c46 = the x-major select (1, 1, 0, 0), c47 = y-major - x-major (-1, -1, 1, 1), c48 = the class thresholds (0.0364, 0.00487, 0.000685,
#   k3th) x |v|^2, c49 = the pulls (P0 - P1, P1 - P2, P2 - P0, P0), c50 = (0, 1, P3, 0).
# keep = max(sil x c44.x, (max(s1, s2 + c44.z) >= 0) x c44.y); a folded vertex is (0, 0, 0, 0) (P2: a zero-length line, no pixel). The class:
# best = min over the FRONT faces of s^2 (else |v|^2), g = best >= thresholds x |v|^2 (SGE), pull = P3 - g.w (P3 - (g.xyz . Q.xyz + Q.w))
# = class 3 below k3th, else 0 / 1 / 2 / 0 as SEM_CLS. One v and one c register per instruction (the NV2A encodes ONE index of each: the
# assembler silently merges two different v registers, so n2 is copied to a temp before the cross product).
# H2 (format F2, 24 B / vertex = 48 B / edge, task 159): v0 = the OWN position FLOAT3 (q in [-1, 1]^3), v1 / v2 = the face normals
# NORMPACKED3, v3 = (d1, d2) NORMSHORT2 (the planes in the quantisation frame): s = n . c39 + d is the FACE-PLANE test, independent of the
# vertex, so both ends of a line decide identically (no half fold). The class's |v|^2 is the vertex's own (the two ends may pull by
# different classes at a threshold: a depth tilt, never a fold). The axis: the edge direction t = n1 x n2 (open edges: t stored in n2), its
# clip derivative T = rows . (t, 0): |dx| ~ |sx (T.x P.w - P.x T.w)|, |dy| likewise - the same value at both ends (a line's projective
# tangent), the CPU's sign-free test without a divide.
H2 = """DP3 R5.x, v1, c[39]
DP3 R5.y, v2, c[39]
ADD R5.xy, R5.xy, v3.xy
ADD R5.w, R5.y, c[44].z
MUL R5.z, R5.x, R5.y
SLT R6.x, R5.z, c[50].x
MAX R6.z, R5.x, R5.w
SGE R6.y, R6.z, c[50].x
MUL R6.xy, R6.xy, c[44].xy
MAX R6.x, R6.x, R6.y
ADD R4.xyz, c[39].xyz, -v0.xyz
DP3 R4.w, R4, R4
MUL R7.xy, R5.xw, R5.xw
SLT R8.xy, c[50].x, R5.xw
ADD R7.xy, R7.xy, -R4.w
MAD R7.xy, R8.xy, R7.xy, R4.w
MIN R7.x, R7.x, R7.y
MUL R8, c[48], R4.w
SGE R9, R7.xxxx, R8
DPH R10.x, R9, c[49]
ADD R10.y, c[50].z, -R10.x
MAD R10.x, -R9.w, R10.y, c[50].z
DPH R0.x, v0, c[40]
DPH R0.y, v0, c[41]
DPH R0.z, v0, c[42]
DPH R0.w, v0, c[43]
ADD R0.z, R0.z, R10.x
MOV R3.xyz, v2
MUL R2.xyz, v1.yzxw, R3.zxyw
MAD R2.xyz, -v1.zxyw, R3.yzxw, R2
ADD R3.xyz, R3, -R2
MAD R2.xyz, R3, c[44].w, R2
DP3 R3.x, R2, c[40]
DP3 R3.y, R2, c[41]
DP3 R3.w, R2, c[43]
MUL R11.xy, R3.xy, R0.w
MAD R11.xy, -R0.xy, R3.w, R11.xy
MUL R11.xy, R11.xy, c[45].xy
MAX R11.xy, R11.xy, -R11.xy
SLT R1.z, R11.x, R11.y
MUL R9, R1.zzzz, c[47]
ADD R9, R9, c[46]
MUL R1.xy, R0.xy, c[45].xy
MAD R1.xy, R0.w, c[45].zw, R1.xy
MUL R11.xy, R1.xy, R9.xy
MAD oT0.xy, R1.yx, R9.zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, R9.zx, R0.w, R1.xy
MAD oT2.xy, -R9.zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MUL R0, R0, R6.x
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# H1 (format F1, 36 B / vertex = 72 B / edge: telem poke seam_hyf / the default for nodes of R >= 4 units): v0 = end A
# FLOAT4 (.w = which end this vertex is), v1 = end B FLOAT3, v2 / v3 = the face normals; s = n . (c39 - A) (A lies on both planes):
# both ends test with A, the class with A's view vector (as the CPU: its end a), the axis from both ends' clip positions (P2A's rule, no divide).
H1 = """ADD R4.xyz, c[39].xyz, -v0.xyz
DP3 R5.x, v2, R4
DP3 R5.y, v3, R4
ADD R5.w, R5.y, c[44].z
MUL R5.z, R5.x, R5.y
SLT R6.x, R5.z, c[50].x
MAX R6.z, R5.x, R5.w
SGE R6.y, R6.z, c[50].x
MUL R6.xy, R6.xy, c[44].xy
MAX R6.x, R6.x, R6.y
DP3 R4.w, R4, R4
MUL R7.xy, R5.xw, R5.xw
SLT R8.xy, c[50].x, R5.xw
ADD R7.xy, R7.xy, -R4.w
MAD R7.xy, R8.xy, R7.xy, R4.w
MIN R7.x, R7.x, R7.y
MUL R8, c[48], R4.w
SGE R9, R7.xxxx, R8
DPH R10.x, R9, c[49]
ADD R10.y, c[50].z, -R10.x
MAD R10.x, -R9.w, R10.y, c[50].z
DPH R2.x, v0, c[40]
DPH R2.y, v0, c[41]
DPH R2.z, v0, c[42]
DPH R2.w, v0, c[43]
DPH R3.x, v1, c[40]
DPH R3.y, v1, c[41]
DPH R3.z, v1, c[42]
DPH R3.w, v1, c[43]
MUL R1.xy, R3.xy, R2.w
MAD R1.xy, -R2.xy, R3.w, R1.xy
MUL R1.xy, R1.xy, c[45].xy
MAX R1.xy, R1.xy, -R1.xy
SLT R1.z, R1.x, R1.y
MUL R9, R1.zzzz, c[47]
ADD R9, R9, c[46]
ADD R3, R3, -R2
MAD R0, R3, v0.w, R2
ADD R0.z, R0.z, R10.x
MUL R1.xy, R0.xy, c[45].xy
MAD R1.xy, R0.w, c[45].zw, R1.xy
MUL R11.xy, R1.xy, R9.xy
MAD oT0.xy, R1.yx, R9.zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, R9.zx, R0.w, R1.xy
MAD oT2.xy, -R9.zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MUL R0, R0, R6.x
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# task 114e HS (format F-S, 32 B / vertex = 64 B / edge, src/seam_hyb.c semk_*): the SKINNED per-edge test on a static per-part edge VB. The test
# is S-CPU's (seam_skin.c): each face's plane in its DOMINANT node's bind space against the camera in that bind space, with the 2 deg margin
# (sin^2 2 deg, a deforming edge sin^2 k_def): F = s > 0 and s^2 > K D^2, B = s < 0 and s^2 > K D^2, silhouette = not (F1 F2) and not (B1 B2),
# crease while a face may be front, open edges always. The face test reads only per-edge data and per-node constants, so both ends of a line
# decide identically (D = the node camera's distance to the part's bind centre: the margin's scale, the same at both ends; S-CPU uses the
# edge's first end). The position is Halo's shader-10 blend of the vertex's two nodes (the rows Halo uploaded, captured: task 114c) applied
# to the dequantised bind position; the class and the LUT axis as H2 (the edge direction through the face-1 dominant node's rotation).
# Inputs: v0 = q (the bind position rel. the part's quantisation box, FLOAT3), v1 / v2 = the face normals (NORMPACKED3; open edges: v2 =
# the edge direction), v3 = (w0, d1, d2, def) NORMSHORT4 (w0 Halo's own s16 weight; d' the planes in the box frame; def 1 = a deforming edge),
# v4 = (a, b, dom1, dom2) PBYTE4 = 4 k + 2 for local node k (the decode gives 4 k + 0.25: ARL floors or rounds to 4 k).
# Constants: c39 = (centre, R) the box, c40..c43 the clip rows (world / first person), c44 = the range row (sil enable, crease enable, s2 offset
# -1e15 for open edges, open: always kept + the stored direction), c45 = (sx, -sy, ox, oy), c46 / c47 the axis selects, c48 the class
# thresholds, c49 / c50 the pulls (as H2), c51 = (K2, Kdef - K2, 255, -1.75); per local node k: c[60 + 4k .. 62 + 4k] Halo's 3 rows,
# c[63 + 4k] = (the camera in the node's bind space in the box frame, its squared length) - hw 60..183 (31 nodes): restored after SEAM.
HS = """MAD R1, v4, c[51].z, c[51].w
ARL A0, R1.z
DP3 R5.x, v1, c[A0+63]
ADD R4.xyz, c[A0+63].xyz, -v0.xyz
MOV R8.x, c[A0+63].w
ARL A0, R1.w
DP3 R5.y, v2, c[A0+63]
MOV R8.y, c[A0+63].w
ADD R5.xy, R5.xy, v3.yz
ADD R5.y, R5.y, c[44].z
MUL R6.xy, R5.xy, R5.xy
MAD R7.x, v3.w, c[51].y, c[51].x
MUL R8.xy, R8.xy, R7.x
SLT R6.xy, R8.xy, R6.xy
SLT R7.xy, c[50].x, R5.xy
SLT R8.xy, R5.xy, c[50].x
MUL R7.xy, R7.xy, R6.xy
MUL R8.xy, R8.xy, R6.xy
MUL R6.x, R7.x, R7.y
MUL R6.y, R8.x, R8.y
MAX R6.z, R6.x, R6.y
ADD R6.z, c[50].y, -R6.z
ADD R6.w, c[50].y, -R6.y
MUL R6.z, R6.z, c[44].x
MUL R6.w, R6.w, c[44].y
MAX R6.x, R6.z, R6.w
MAX R6.x, R6.x, c[44].w
DP3 R4.w, R4, R4
MUL R7.xy, R5.xy, R5.xy
ADD R7.xy, R7.xy, -R4.w
ADD R9.xy, c[50].y, -R8.xy
MAD R7.xy, R9.xy, R7.xy, R4.w
MIN R7.x, R7.x, R7.y
MUL R8, c[48], R4.w
SGE R9, R7.xxxx, R8
DPH R10.x, R9, c[49]
ADD R10.y, c[50].z, -R10.x
MAD R10.x, -R9.w, R10.y, c[50].z
MAD R2.xyz, v0.xyz, c[39].w, c[39].xyz
ARL A0, R1.x
MUL R3, v3.x, c[A0+60]
MUL R4, v3.x, c[A0+61]
MUL R5, v3.x, c[A0+62]
ARL A0, R1.y
ADD R7.x, c[50].y, -v3.x
MAD R3, R7.x, c[A0+60], R3
MAD R4, R7.x, c[A0+61], R4
MAD R5, R7.x, c[A0+62], R5
DPH R9.x, R2, R3
DPH R9.y, R2, R4
DPH R9.z, R2, R5
DPH R0.x, R9, c[40]
DPH R0.y, R9, c[41]
DPH R0.z, R9, c[42]
DPH R0.w, R9, c[43]
ADD R0.z, R0.z, R10.x
MOV R3.xyz, v2
MUL R2.xyz, v1.yzxw, R3.zxyw
MAD R2.xyz, -v1.zxyw, R3.yzxw, R2
ADD R3.xyz, R3, -R2
MAD R2.xyz, R3, c[44].w, R2
ARL A0, R1.z
DP3 R7.x, R2, c[A0+60]
DP3 R7.y, R2, c[A0+61]
DP3 R7.z, R2, c[A0+62]
DP3 R3.x, R7, c[40]
DP3 R3.y, R7, c[41]
DP3 R3.w, R7, c[43]
MUL R11.xy, R3.xy, R0.w
MAD R11.xy, -R0.xy, R3.w, R11.xy
MUL R11.xy, R11.xy, c[45].xy
MAX R11.xy, R11.xy, -R11.xy
SLT R1.z, R11.x, R11.y
MUL R9, R1.zzzz, c[47]
ADD R9, R9, c[46]
MUL R1.xy, R0.xy, c[45].xy
MAD R1.xy, R0.w, c[45].zw, R1.xy
MUL R11.xy, R1.xy, R9.xy
MAD oT0.xy, R1.yx, R9.zw, R11.xy
MOV oT0.w, R0.w
MAD oT1.xy, R9.zx, R0.w, R1.xy
MAD oT2.xy, -R9.zx, R0.w, R1.xy
MOV oT1.w, R0.w
MOV oT2.w, R0.w
MUL R0, R0, R6.x
MOV oPos, R0
MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w
MAD oPos.xyz, R12, R1.x, c[59]
"""
# Halo's shader 0 (0x1E1468) instructions 5 and 6: MUL oPos.xyz, R12, c[58] + RCC R1.x, R12.w / MAD oPos.xyz, R12, R1.x, c[59]
HALO_EPI = ([0x00000000, 0x0647401B, 0xC4361BFF, 0x1078E800], [0x00000000, 0x0087601B, 0xC400286C, 0x3070E801])
TEXOUT_PS = {'combiners': [{'rgb': {'a': 't0', 'b': 'one', 'sum': 'r0'}, 'alpha': {'a': 't0', 'b': 'one', 'sum': 'r0'}}],
             'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r0', 'g': 'r0.a'}, 'mux_msb': True,
             'texmodes': ['project2d', 'none', 'none', 'none']}
MASK_RGB = 0xFFFF00FF                                                        # opaque magenta (A R G B)
MASK_PS = {'combiners': [{'rgb': {'a': 'c0', 'b': 'one', 'sum': 'r0'}, 'alpha': {'a': 'c0', 'b': 'one', 'sum': 'r0'}, 'c0': hex(MASK_RGB)}],
           'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r0', 'g': 'r0.a'}, 'mux_msb': True,
           'texmodes': ['none', 'none', 'none', 'none']}
# task 068, the frame-contrast service: 4 bilinear taps of the scene (t0..t3, one per quadrant of an 80 x 45 cell) -> their lumas (Rec. 601
# 77 / 150 / 28) in r / g / b / a of the cell's pixel: the CPU takes min / max of the four (intra-cell contrast) without a second pass
LUMA = '0x004D961C'
CTR_PS = {'combiners': [
    {'rgb': {'a': 't0', 'b': 'c0', 'c': 't1', 'd': 'c0', 'ab': 'r0', 'cd': 'r1', 'ab_op': 'dot', 'cd_op': 'dot'}, 'c0': LUMA},   # r0 = l0, r1 = l1
    {'rgb': {'a': 't2', 'b': 'c0', 'c': 't3', 'd': 'c0', 'ab': 't2', 'cd': 't3', 'ab_op': 'dot', 'cd_op': 'dot'}, 'c0': LUMA},   # t2 = l2, t3 = l3
    {'rgb': {'a': 'r0', 'b': 'c0', 'c': 'r1', 'd': 'c1', 'sum': 'r0'}, 'c0': '0x00FF0000', 'c1': '0x0000FF00',                    # r0 = (l0, l1, 0)
     'alpha': {'a': 't3.b', 'b': 'one', 'ab': 'r1'}},                                                                             # r1.a = l3
    {'rgb': {'a': 'r0', 'b': 'one', 'c': 't2', 'd': 'c0', 'sum': 'r0'}, 'c0': '0x000000FF'}],                                     # r0 = (l0, l1, l2)
    'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r0', 'g': 'r1.a'}, 'mux_msb': True}
# task 068 round 8, COLOUR-AWARE: 4 taps (TL, TR, BL, BR of a square, 8 px apart) -> the squared RGB distance of the 4 neighbour pairs,
# x16 (the differences are scaled x4 before the dot: a grey step d per channel reads 48 d^2, saturating at d ~ 0.144), in r / g / b / a:
# (0,1) (2,3) (0,2) (1,3). An iso-luminant colour edge reads as contrast (luma did not). BLENDOP MAX combines passes; the CPU takes the max
CTR_GPS = {'combiners': [
    {'rgb': {'a': 't0', 'b': 'one', 'c': 't1|signedneg', 'd': 'one', 'sum': 'r0', 'scale': 'x4'}},     # r0 = 4 (t0 - t1)
    {'rgb': {'a': 't2', 'b': 'one', 'c': 't3|signedneg', 'd': 'one', 'sum': 'r1', 'scale': 'x4'}},     # r1 = 4 (t2 - t3)
    {'rgb': {'a': 't0', 'b': 'one', 'c': 't2|signedneg', 'd': 'one', 'sum': 'v0', 'scale': 'x4'}},     # v0 = 4 (t0 - t2)
    {'rgb': {'a': 't1', 'b': 'one', 'c': 't3|signedneg', 'd': 'one', 'sum': 'v1', 'scale': 'x4'}},     # v1 = 4 (t1 - t3)
    {'rgb': {'a': 'r0|signed', 'b': 'r0|signed', 'c': 'r1|signed', 'd': 'r1|signed', 'ab': 'r0', 'cd': 'r1', 'ab_op': 'dot', 'cd_op': 'dot'}},
    {'rgb': {'a': 'v0|signed', 'b': 'v0|signed', 'c': 'v1|signed', 'd': 'v1|signed', 'ab': 't0', 'cd': 't1', 'ab_op': 'dot', 'cd_op': 'dot'}},
    {'rgb': {'a': 'r0', 'b': 'c0', 'c': 'r1', 'd': 'c1', 'sum': 'r0'}, 'c0': '0x00FF0000', 'c1': '0x0000FF00',
     'alpha': {'a': 't1.b', 'b': 'one', 'ab': 'r1'}},
    {'rgb': {'a': 'r0', 'b': 'one', 'c': 't0', 'd': 'c0', 'sum': 'r0'}, 'c0': '0x000000FF'}],
    'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r0', 'g': 'r1.a'}, 'mux_msb': True}

# task 068 round 6, MEDIUM / QUALITY4: 4 distinct taps -> per fragment max and min of the 4 lumas (MUX on r0.a = l_a / 2 + (1 - l_b) / 2,
# i.e. >= 0.5 iff l_a >= l_b), written as (max, 1 - min, max, 1 - min): the QUALITY read decodes it; BLENDOP MAX combines passes
CTR_MPS = {'combiners': [
    {'rgb': {'a': 't0', 'b': 'c0', 'c': 't1', 'd': 'c0', 'ab': 'r0', 'cd': 'r1', 'ab_op': 'dot', 'cd_op': 'dot'}, 'c0': LUMA},   # r0 = l0, r1 = l1
    {'rgb': {'a': 't2', 'b': 'c0', 'c': 't3', 'd': 'c0', 'ab': 't2', 'cd': 't3', 'ab_op': 'dot', 'cd_op': 'dot'}, 'c0': LUMA,    # t2 = l2, t3 = l3
     'alpha': {'a': 'r0.b', 'b': 'half', 'c': 'r1.b|inv', 'd': 'half', 'sum': 'r0'}},                                          # r0.a: l0 >= l1
    {'rgb': {'a': 'r1', 'b': 'one', 'c': 'r0', 'd': 'one', 'mux': True, 'sum': 't0'},                                           # t0 = max01
     'alpha': {'a': 'r0.b', 'b': 'one', 'c': 'r1.b', 'd': 'one', 'mux': True, 'sum': 't0'}},                                    # t0.a = min01
    {'alpha': {'a': 't2.b', 'b': 'half', 'c': 't3.b|inv', 'd': 'half', 'sum': 'r0'}},                                           # r0.a: l2 >= l3
    {'rgb': {'a': 't3', 'b': 'one', 'c': 't2', 'd': 'one', 'mux': True, 'sum': 't1'},                                           # t1 = max23
     'alpha': {'a': 't2.b', 'b': 'one', 'c': 't3.b', 'd': 'one', 'mux': True, 'sum': 't1'}},                                    # t1.a = min23
    {'alpha': {'a': 't0.b', 'b': 'half', 'c': 't1.b|inv', 'd': 'half', 'sum': 'r0'}},                                           # r0.a: max01 >= max23
    {'rgb': {'a': 't1', 'b': 'one', 'c': 't0', 'd': 'one', 'mux': True, 'sum': 't2'},                                           # t2 = max
     'alpha': {'a': 't0', 'b': 'half', 'c': 't1|inv', 'd': 'half', 'sum': 'r0'}},                                               # r0.a: min01 >= min23
    {'alpha': {'a': 't0', 'b': 'one', 'c': 't1', 'd': 'one', 'mux': True, 'sum': 't3'}}],                                       # t3.a = min
    'final': {'a': 'c0', 'b': 't2', 'c': 't3.a|inv', 'd': 'zero', 'g': 't3.a|inv', 'c0': '0x00FF00FF'}, 'mux_msb': True}

# task 068 round 4, QUALITY mode: 2 bilinear taps (t0, t1; t2 / t3 bound, unread) -> (l0, 1 - l0, l1, 1 - l1) in r / g / b / a; 8 passes
# into the 80 x 45 target with BLENDOP MAX: r / b = the max luma of the cell's 16 taps, g / a = 1 - the min
CTR_QPS = {'combiners': [
    {'rgb': {'a': 't0', 'b': 'c0', 'c': 't1', 'd': 'c0', 'ab': 'r0', 'cd': 'r1', 'ab_op': 'dot', 'cd_op': 'dot'}, 'c0': LUMA},   # r0 = l0, r1 = l1
    {'rgb': {'a': 'r0', 'b': 'c0', 'c': 'r0|inv', 'd': 'c1', 'sum': 't0'}, 'c0': '0x00FF0000', 'c1': '0x0000FF00'},              # t0 = (l0, 1 - l0, 0)
    {'rgb': {'a': 't0', 'b': 'one', 'c': 'r1', 'd': 'c0', 'sum': 'r0'}, 'c0': '0x000000FF',                                      # r0 = (l0, 1 - l0, l1)
     'alpha': {'a': 'r1.b|inv', 'b': 'one', 'ab': 'r1'}}],                                                                       # r1.a = 1 - l1
    'final': {'a': 'zero', 'b': 'zero', 'c': 'zero', 'd': 'r0', 'g': 'r1.a'}, 'mux_msb': True}


def vsh(src):
    """assembled words (n x 4) with Halo's own epilogue pair"""
    from nv2a_vsh.assemble import assemble
    out, err = assemble(src)
    if err: raise SystemExit('nv2a-vsh: %s' % err)
    out = [list(x) for x in out]
    if out[-1] != list(HALO_EPI[1]): raise SystemExit('epilogue MAD differs from Halo shader 0: %s' % out[-1])
    out[-2] = list(HALO_EPI[0])
    return out


def p1_words():
    sub = json.load(open(SUB))
    return rc.encode(sub['passes'][0]['ps'])


def carr(name, words, comment, const=True):
    rows = ['    ' + ', '.join('0x%08Xu' % x for x in words[i:i + 4]) + ',' for i in range(0, len(words), 4)]
    return 'static %su32 %s[%d] = {   /* %s */\n%s\n};' % ('const ' if const else '', name, len(words), comment, '\n'.join(rows))


def generate():
    out = ['/* seam_tab.h - GENERATED by tools/seam_gen.py . Do not edit: tests/emu_gpu.py regenerates it and fails on any',
           ' * difference. Vertex program: nv2a-vsh assembly of LV-R (seam2 design 2.3) with Halo\'s own epilogue words; the array = the',
           ' * xsasm header (0x2078 | n << 16, D3D CreateVertexShader\'s function format) + n x 4 words; constants hw 40..48 (LV-R) / 39..57 (LV-S) (R-C free set).',
           ' * Pixel shaders: rc.py encode (60 words); writable (gpu_ps_program writes an explicit final combiner into a def without one). */',
           '#define SE_HW_ROWS %du                                 /* c40..c43 clip rows */' % HW_ROWS,
           '#define SE_HW_TEX  %du                                 /* c44 / c45 LUT rows, c46 / c47 screen rows, c48 minor step */' % HW_TEX,
           '#define SE_HW_SN   %du                                 /* LV-S: c39..c50 4 node blocks x 3 rows */' % HW_SN,
           '#define SE_HW_SR   %du                                 /* c51..c54 clip rows (c53.w the pull) */' % HW_SR,
           '#define SE_HW_SA   %du                                 /* c55 screen rows, c56 axis select, c57 rank thresholds */' % HW_SA]
    w = vsh(LVR)
    out.append(carr('se_vs_lvr', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'LV-R: rigid / BSP lines, v0 FLOAT3, %d instructions' % len(w)))
    w = vsh(LVS)
    out.append(carr('se_vs_lvs', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'LV-S : skinned lines, Halo type-5 decl 0x1E1400, %d instructions' % len(w)))
    out.append(carr('se_ps_p1', p1_words(), 'P1_lines PS-S of seam2 submission.json: rgb = t1 beta + t2 (1 - beta), alpha = w', const=False))
    out.append(carr('se_ps_mask', rc.encode(MASK_PS), 'debug mask (seam_dbg 1): rgb = magenta, alpha 1, no texture', const=False))
    w = vsh(H2); out.append('#define SE_H2_N %du' % len(w))
    out.append(carr('se_vs_h2', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'S-HYB F2 (own position float3, two np3 normals, two plane d ns2: 24 B / vertex), %d instructions' % len(w)))
    w = vsh(H1); out.append('#define SE_H1_N %du' % len(w))
    out.append(carr('se_vs_h1', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'S-HYB F1 (ends float4/float3, two np3 normals: 36 B / vertex), %d instructions' % len(w)))
    w = vsh(HS); out.append('#define SE_HS_N %du' % len(w))
    out.append(carr('se_vs_hs', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'S-HYB skinned F-S (float3 position, np3 normals, ns4 weight / planes / def, pbyte4 nodes: 32 B / vertex), %d instructions' % len(w)))
    out.append(carr('se_ps_ctrg', rc.encode(CTR_GPS), 'COLOUR-AWARE (CHEAP, every flavour): squared RGB distance x16 of 4 neighbour tap pairs in r / g / b / a', const=False))
    out.append('#ifdef TELEM')
    w = vsh(P2A); out.append('#define SE_P2A_N %du' % len(w))
    out.append(carr('se_vs_p2a', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'P2 probe , S-HYB per-edge test, both ends per vertex (F1 / F0), %d instructions' % len(w)))
    w = vsh(P2B); out.append('#define SE_P2B_N %du' % len(w))
    out.append(carr('se_vs_p2b', [0x2078 | len(w) << 16] + [x for i in w for x in i], 'P2 probe , S-HYB per-edge test, own position only (F2), %d instructions' % len(w)))
    out.append(carr('se_ps_ctrm', rc.encode(CTR_MPS), 'MEDIUM / QUALITY4 (telem): r / g / b / a = max, 1 - min, max, 1 - min of 4 taps (MUX)', const=False))
    out.append(carr('se_ps_ctrq', rc.encode(CTR_QPS), 'QUALITY (telem): r / g / b / a = l0, 1 - l0, l1, 1 - l1 (blended MAX over 8 passes)', const=False))
    out.append(carr('se_ps_tex', rc.encode(TEXOUT_PS), 'texture out: rgb = t0, alpha = t0.a (the probe\'s side LUT, telem)', const=False))
    out.append('#endif')
    return '\n'.join(out) + '\n'


def main():
    t = generate()
    if '--print' in sys.argv: sys.stdout.write(t); return 0
    if '--check' in sys.argv:
        try: cur = open(OUT).read()
        except OSError: cur = None
        if cur != t: print('src/seam_tab.h is out of date: python3 tools/seam_gen.py'); return 1
        print('src/seam_tab.h is up to date'); return 0
    with open(OUT, 'w') as f: f.write(t)
    print('wrote', OUT, len(t), 'bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
