#!/usr/bin/env python3
"""check_isa.py - the Xbox CPU is a Pentium III (MMX + SSE1, no SSE2+).
Disassembles the code bytes nasm emitted for every source line that touches an xmm/mm register
(via a nasm listing) and fails on any instruction capstone tags as SSE2 or newer.
The C module is built in a per-run temp dir (<t>/gen, like build.py), never in src/gen.
usage: python3 tools/check_isa.py [src/halo720.asm] [--opt O2|Os|O3] [--telem [--study] | --playtest [--agent]] [--cave-size 0x88000]
--cave-size (or the environment's H720_CAVE_SIZE): the cave the C module must fit, when the build under test was made with a
non-default one (task 072: an -O3 module or the ptagent flavour "did not fit" the default cave and the check failed for that alone).
A failure names every offending instruction (address, mnemonic, the function from the module's symbols)."""
import argparse, os, re, subprocess, sys, tempfile
from capstone import Cs, CS_ARCH_X86, CS_MODE_32
from capstone import x86_const as X
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import OPT_LEVELS, info
ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument('src', nargs='?', default=os.path.join(ROOT, 'src', 'halo720.asm'))
ap.add_argument('--opt', choices=OPT_LEVELS)
ap.add_argument('--cave-size', default=os.environ.get('H720_CAVE_SIZE'), type=lambda x: int(x, 0))
FLAGS = ('telem', 'study', 'playtest', 'agent', 'guard', 'owner-test', 'dbg-stats')
for flag in FLAGS: ap.add_argument('--' + flag, action='store_true')
a = ap.parse_args()
GUARD, TELEM, STUDY, PLAYTEST, AGENT = a.guard, a.telem, a.study, a.playtest, a.agent
if GUARD and not TELEM: ap.error('--guard requires --telem')
if STUDY and not TELEM: ap.error('--study requires --telem')
if AGENT and not PLAYTEST: ap.error('--agent requires --playtest')
if PLAYTEST and (TELEM or STUDY): ap.error('--playtest cannot be combined with --telem / --study')
OWNER = a.owner_test
if OWNER and not (PLAYTEST or TELEM): ap.error('--owner-test needs --playtest or --telem (task 215 F6)')
src = os.path.abspath(a.src)
BAD = {getattr(X, n) for n in dir(X) if re.match(r'X86_GRP_(SSE2|SSE3|SSSE3|SSE41|SSE42|SSE4A|AVX|AVX2|AVX512|FMA|FMA4|3DNOW|AES|PCLMUL|SHA|CMOV_never)$', n)}
# task 072, what capstone's groups get wrong for a Pentium III: PAUSE (F3 90) is tagged SSE2 but runs as REP NOP there (allowed);
# PADDQ / PSUBQ / PMULUDQ on mm registers came with SSE2 and are tagged only MMX (refused).
# Sweep each ELF function separately: data must neither look like instructions nor stop decoding later code.
OK_MN = {'pause'}; BAD_MN = {'paddq', 'psubq', 'pmuludq'}
def not_p3(ins): return ins.mnemonic not in OK_MN and (bool(set(ins.groups) & BAD) or ins.mnemonic in BAD_MN)
import sysutil
import deploy_safety as DS                                       # win_flags(): no console window on Windows (#151)
import build_c                                                    # v2.11-perf35: the C module too (first: the asm includes its symbols)
try: I = info(*['--' + f for f in FLAGS if vars(a)[f.replace('-', '_')]], *(['--opt', a.opt] if a.opt else []))
except ValueError as e: ap.error(str(e))
OPT, CDEF, FL = I['opt'], I['c_defines'], I['flavour']; CAVE = a.cave_size if a.cave_size is not None else I['cave_size']
print('ISA build: %s -%s, cave 0x%x' % (FL, OPT, CAVE), flush=True)
with tempfile.TemporaryDirectory(prefix='h720-isa-') as t:
    CB, _ = build_c.build(os.path.join(t, 'gen'), defines=CDEF, max_size=CAVE - I['occ_off'], opt=OPT)
    cblob = open(CB, 'rb').read()
    symbols = subprocess.check_output([sysutil.tool('objdump'), '-t', os.path.join(t, 'gen', 'occ.elf')], text=True, creationflags=DS.win_flags())
    functions = [(int(m_[1], 16), int(m_[2], 16), m_[3]) for m_ in
                 re.finditer(r'^([0-9a-f]+)\s+\w+\s+F\s+\.all\s+([0-9a-f]+)\s+(\S+)$', symbols, re.M)]
    if not functions: sys.exit('ISA check: no C function symbols found; refusing an empty scan')
    # the nasm %define lines are the build's own (h720-build --info: asm_defines = flavour flags + IP_EN_SRC; #355), not a copy
    w = os.path.join(t, 'w.asm'); lst = os.path.join(t, 'w.lst')
    open(w, 'w').write("%%define BUILD_TAG 'isa'\n%%define CAVE_SIZE 0x%x\n%%define CAVE_SIZE_REL 0x%x\n%s%%include \"%s\"\n" % (CAVE, CAVE, I['asm_defines'], src.replace('\\', '/')))
    subprocess.check_call([sysutil.tool('nasm'), '-f', 'bin', '-I', t + '/', '-I', os.path.dirname(src) + '/', '-o', os.path.join(t, 'o.bin'), '-l', lst, w], cwd=t, creationflags=DS.win_flags())
    md = Cs(CS_ARCH_X86, CS_MODE_32); md.detail = True
    bad = 0; n = 0
    for line in open(lst, errors='replace'):
        m = re.match(r'\s*(\d+)\s+([0-9A-F]{8})\s+([0-9A-F]+)\s+(.*)', line)
        if not m or not re.search(r'\b(xmm\d|mm\d)\b', m.group(4), re.I): continue
        code = bytes.fromhex(m.group(3)); n += 1
        for ins in md.disasm(code, I['org'] + int(m.group(2), 16)):
            if not_p3(ins):
                bad += 1; print('  NOT PENTIUM III:', hex(ins.address), ins.mnemonic, ins.op_str, ' <-', m.group(4).strip()[:70])
nc = 0; names = {}
for va, size, fn in sorted(functions):
    off = va - I['org'] - I['occ_off']
    decoded = 0
    for ins in md.disasm(cblob[off:off + size], va):
        decoded += ins.size; nc += 1
        if not_p3(ins):
            grp = ','.join(sorted(ins.group_name(g_) for g_ in set(ins.groups) & BAD)) or 'sse2 (mm form)'
            bad += 1; names[ins.mnemonic] = names.get(ins.mnemonic, 0) + 1; print('  NOT PENTIUM III (occ.c):', hex(ins.address), ins.mnemonic, ins.op_str, '[%s] in %s' % (grp, fn))
    if decoded != size:
        bad += 1; print('  INCOMPLETE ISA SCAN:', hex(va + decoded), 'in', fn, '(%d/%d bytes)' % (decoded, size))
print('C module: %d instructions checked' % nc)
print('ISA check: %d SIMD instructions, %d not supported by the Xbox CPU -> %s' % (n, bad, 'OK' if not bad else 'FAIL' + (': ' + ', '.join('%s x %d' % x_ for x_ in sorted(names.items())) if names else '')))
sys.exit(1 if bad else 0)
