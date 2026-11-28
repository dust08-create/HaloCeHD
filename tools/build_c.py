#!/usr/bin/env python3
"""build_c.py - compile src/occ.c (Pentium III: MMX + SSE1) and link it flat at
OCC_VA inside the cave -> <gen>/occ.bin + <gen>/occ_syms.inc (nasm equates OCC_<name>).
occ.c selects dev/ and playtest/ through build guards; release opens neither folder.
halo720.asm pads to OCC_OFF and incbins the blob. Called by build.py / check_isa.py with a per-run
temp dir <t>/gen (nasm runs in <t> with -I <t>/ first, so "gen/..." resolves there, never to src/gen).
usage: python3 tools/build_c.py <gen dir>"""
import os, re, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORG = 0x3B5000
OCC_OFF = 0x178C0 # Release C offset: smallest 64-byte-aligned gap after the asm part (O2).
OCC_OFF_DEBUG = 0x1D000 # TELEM (including ptagent) C offset.
OCC_OFF_FR = 0x1D000 # FLIGHTREC C offset (telem).
OCC_OFF_PT = 0x1A000 # Playtest C offset; ptagent uses TELEM offset.
OCC_VA = ORG + OCC_OFF
OCC_OFF_STUDY = 0x1EB00 # Study C offset; keep 64-byte alignment.
def occ_off(defines=()):
    return (OCC_OFF_STUDY if 'TICKSTUDY' in defines else OCC_OFF_FR if 'FLIGHTREC' in defines else OCC_OFF_DEBUG if 'TELEM' in defines else OCC_OFF_PT if 'PLAYTEST' in defines
            else OCC_OFF)   # PTAGENT implies both (TELEM: OCC_OFF_DEBUG)
OCC_MAX = 0x24000 # Standalone builder default; build.py supplies flavour-specific room.
CFLAGS = ['-m32', '-march=pentium3', '-mtune=pentium3', '-msse', '-mno-sse2', '-mfpmath=sse', '-O2',
          '-ffreestanding', '-fno-builtin', '-fno-pic', '-fno-pie', '-fno-stack-protector',
          '-fno-asynchronous-unwind-tables', '-fno-unwind-tables', '-fsingle-precision-constant',
          '-mstackrealign', '-fno-tree-loop-distribute-patterns', '-Wall', '-Wno-unused-variable',
          '-Werror=frame-larger-than=4096']   # error above 4 KB of stack frame in every flavour

# H720_CC selects gcc (default) or clang; H720_COPT defaults to -O2.
# Clang omits -fsingle-precision-constant and -fno-tree-loop-distribute-patterns.
CC = os.environ.get('H720_CC', 'gcc')
COPT = os.environ.get('H720_COPT', '-O2')
CEXTRA = os.environ.get('H720_CEXTRA', '').split()          # (e.g. -ffunction-sections -fdata-sections)
LDEXTRA = os.environ.get('H720_LDEXTRA', '').split()        # (e.g. --gc-sections)
GCC_ONLY = ('-fsingle-precision-constant', '-fno-tree-loop-distribute-patterns')
def cflags(opt=None):
    f = [('-' + opt if opt else COPT) if x == '-O2' else x for x in CFLAGS]
    if CC.startswith('clang'): f = [x for x in f if x not in GCC_ONLY] + ['--target=i386-unknown-none-elf', '-Wno-unknown-pragmas']
    # An explicit level must also win over an optimization in the legacy extra flags.
    return f + [x for x in CEXTRA if opt is None or not x.startswith('-O')]

# Layer contract: stock/ L0, hal/ L1 and features/ L3 use strict flags; L0 is header-only.
# occ.c is one translation unit using CFLAGS. Integer-only layers reject float/SIMD
# with -mgeneral-regs-only. Features always link because asm uses OCC_ equates
# invisible to ld. HAL objects form an archive, costing bytes only when called.
STRICT = ['-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wswitch-enum', '-Wshadow', '-Wstrict-prototypes']
FEATURE_SRC = ['src/features/shadows.c']
HAL_SRC = ['src/hal/rt.c', 'src/hal/scis.c', 'src/hal/proj.c', 'src/hal/proj_tri.c']
LAYER_SRC = FEATURE_SRC + HAL_SRC
INT_ONLY = ('src/hal/rt.c', 'src/hal/scis.c')
def layer_flags(rel, defines=(), opt=None):
    f = [x for x in cflags(opt) if x not in ('-Wall', '-Wno-unused-variable')] + STRICT
    if rel in INT_ONLY: f.append('-mgeneral-regs-only')
    return [CC] + f + ['-D' + d for d in defines] + ['-I', os.path.join(ROOT, 'src')]
def layer_objects(gen, defines=(), opt=None):
    """-> [feature objects..., hal archive]: the ld inputs after occ.o"""
    objs, hal = [], []
    for rel in LAYER_SRC:
        o = os.path.join(gen, rel.replace('/', '_')[:-2] + '.o')
        subprocess.check_call(layer_flags(rel, defines, opt) + ['-c', os.path.join(ROOT, rel), '-o', o])
        (hal if rel in HAL_SRC else objs).append(o)
    lib = os.path.join(gen, 'libhal.a')
    if os.path.exists(lib): os.remove(lib)
    subprocess.check_call(['ar', 'rcs', lib] + hal)
    return objs + [lib]

def build(gen, src=os.path.join(ROOT, 'src', 'occ.c'), defines=(), max_size=OCC_MAX, opt=None):
    off = occ_off(defines); va = ORG + off
    os.makedirs(gen, exist_ok=True)
    if 'FLIGHTREC' in defines:
        from fr_imports import generate
        from pathlib import Path
        generate(Path(gen) / 'fr_imports.h')
    o = os.path.join(gen, 'occ.o'); elf = os.path.join(gen, 'occ.elf'); binf = os.path.join(gen, 'occ.bin')
    ld = os.path.join(gen, 'occ.ld')
    open(ld, 'w').write('SECTIONS { . = 0x%x; .all : { *(.text*) *(.rodata*) *(.data*) *(.bss*) *(COMMON) } /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) } }\n' % va)
    subprocess.check_call([CC] + cflags(opt) + (['-fdata-sections'] if 'GUARD' in defines else []) + ['-D' + d for d in defines] + ['-I', gen, '-c', src, '-o', o])
    if 'GUARD' in defines:
        from fr_guards import linker
        open(ld, 'w').write(linker(va, o))
    lay = layer_objects(gen, defines, opt)
    subprocess.check_call(['ld', '-m', 'elf_i386'] + LDEXTRA + ['-T', ld, '-o', elf, o] + lay)
    subprocess.check_call(['objcopy', '-O', 'binary', '--set-section-flags', '.all=alloc,load,contents', elf, binf])
    blob = open(binf, 'rb').read()
    if len(blob) > max_size: sys.exit('occ.bin too big: 0x%x > 0x%x (grow --cave-size)' % (len(blob), max_size))
    syms = subprocess.check_output(['nm', elf]).decode().split('\n')
    with open(os.path.join(gen, 'occ_syms.inc'), 'w') as f:
        f.write('; generated by tools/build_c.py\nOCC_OFF equ 0x%x\nOCC_VA equ 0x%x\nOCC_SIZE equ 0x%x\n' % (off, va, len(blob)))
        for l in syms:
            m = re.match(r'([0-9a-f]{8}) [TtDdBbRr] (\w+)$', l)
            if m and not m.group(2).startswith('.'):
                f.write('OCC_%s equ 0x%s\n' % (m.group(2), m.group(1)))
    return binf, len(blob)

if __name__ == '__main__':
    if len(sys.argv) != 2: sys.exit(__doc__)
    b, n = build(sys.argv[1]); print(b, hex(n))
