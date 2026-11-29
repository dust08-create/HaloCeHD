#!/usr/bin/env python3
"""seam_gen.py - task 031 (SEAM prototype stage 1): the GPU programs of src/seam.c -> src/seam_tab.h (every build flavour).
Renamed from task 028's seam2_gen.py and cut to the production programs (plan docs/modules/geaa.md 2.1).

  gate seamtab --write / --print (Rust, D-proc-81) writes src/seam_tab.h; the gate's seamtab check fails when it is stale.
  This module stays a library for tests/emu_gpu.py (generate(), vsh(), the programs of tools/seam_progs.toml).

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
import json, os, sys, tomllib

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, 'aa_eval'))
import rc                                                                    # noqa: E402

SUB = os.path.join(ROOT, 'tests', 'data', 'aa-comp', 'r2', 'seam2', 'submission.json')
with open(os.path.join(HERE, 'seam_progs.toml'), 'rb') as _f:                # LVR ... HS, HALO_EPI, the PS specs, HW_* (gate seamtab reads it too)
    globals().update(tomllib.load(_f))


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
