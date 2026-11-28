#!/usr/bin/env python3
"""
build.py - one-command build of the Halo 720p mod XBE from STOCK.

  stock base/defaultHaloCE.xbe (sha256 checked)
   -> add .cave section (xbe_add_section.py, size CAVE_SIZES[flavour] or --cave-size)
   -> InitFlags &= ~XINIT_LIMIT_DEVKIT_MEMORY (0x4)
   -> 5-byte hook at 0x15CB1: CALL 0x56960 -> CALL <cave VA>
   -> nasm src/halo720.asm -> cave bin (+ .map), size-checked, written to cave
   -> builds/<tag>.xbe  (+ .map .syms .nm .json manifest), prints commit, sha256 + cave usage
Refuses a dirty git tree or a --src that is not a tracked file of this repo (--dirty overrides), and
existing outputs (--force overrides). Outputs are made in a temp dir and renamed into place at the end, xbe last.
The C module is built in a per-run temp dir (<t>/gen), never in src/gen: nasm runs with cwd <t>
and -I <t>/ ahead of -I src/ (nasm searches cwd, then -I dirs in order).

usage: python3 tools/build.py <tag> [--cave-size 0x60000] [--image-size exact|xploder] [--telem [--study] | --playtest [--agent]]
       [--opt O2|Os|O3] [--dirty] [--force]   (nasm, gcc, binutils on PATH)
Explicit --opt appends -o2/-os/-o3 to the tag once; omitted uses the O2 tag and bytes.
Flavours (docs/ARCHITECTURE.md "Build flavours"): release (default), --telem (debug), --playtest (release + bug snapshots
and crash capture; defines PLAYTEST for the asm and the C module), --playtest --agent (AGENT-ONLY
playtest + the telem network agent for tools/hw.py; defines PLAYTEST + TELEM + PTAGENT; tag must contain 'pta'; never shipped).
--owner-test: OWNER A/B build = a dev flavour (--playtest or --telem, never release) + OWNERTEST (asm + C): the
owner's pad switches (today: the shadow-batch switch, BACK + D-pad RIGHT / LEFT, label at boot); the tag must end in 'o' before
the flavour suffix (e.g. t215co, t215cop, t215cos, t215copta). Normal playtest / telem builds keep their pad combos.
"""
import argparse, datetime, hashlib, json, os, re, shutil, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from xbe_add_section import add_section

STOCK_SHA = 'ed3a8e962351ad6c4b3b620768fb6a0bda658963390252439ea036d5ede3a3ac'
HOOK_VA, HOOK_ORIG = 0x15CB1, bytes.fromhex('e8aa0c0400')   # CALL 0x56960
ORG = 0x3B5000                                               # must match ORG in asm
HW_IMAGE_END = 0x425000                                      # HW-checked page-table limit
OPT_LEVELS = ('O2', 'Os', 'O3')
OWNER_TAG = re.compile(r'(?<!-)o(p|s|pta)?(-o2|-os|-o3)?$')          # --owner-test tags (t215co, t215cop, t215cos, t215copta)
# Default cave size by flavour. Image end = ORG + size; validate page tables
# against HW_IMAGE_END. Cave growth is permitted as features require.
# MEM v0 + the shadow round batch (every flavour, release C about +0x2C00 including about 7 KB BSS-in-image).
CAVE_SIZES = {'release': 0x6E000, 'telem': 0xB0000, 'study': 0xB1000, 'playtest': 0x77000,
              'ptagent': 0xA8000}
CAVE_SIZES_OPT = {'O3': {'release': 0x78000, 'playtest': 0x82000, 'telem': 0xC9000,
                          'study': 0xCB000, 'ptagent': 0xBD000}}   # O3: same page growth as O2, unmeasured at O3

def cave_size(name, opt):
    return CAVE_SIZES_OPT.get(opt, {}).get(name, CAVE_SIZES[name])

def optimization(opt=None):
    """CLI overrides the legacy compiler-matrix environment; ordinary builds stay O2."""
    import build_c
    level = opt if opt is not None else build_c.COPT.removeprefix('-')
    if level not in OPT_LEVELS:
        raise ValueError('unsupported optimization %s (use --opt O2, Os or O3)' % level)
    return level

def opt_tag(tag, opt):
    """An explicit optimization owns a suffix; reject a contradictory suffix."""
    suffix = '-' + (opt or 'O2').lower()
    match = re.search(r'-(o2|os|o3)$', tag)
    if match and match.group() != suffix:
        raise ValueError('tag optimization suffix conflicts with --opt %s' % opt)
    return tag if opt is None or tag.endswith(suffix) else tag + suffix

def isa_flags(manifest):
    """Rebuild the manifest's exact flavour / level for source ISA checks (old manifests = O2)."""
    flags = manifest.get('flags', {})
    return ([f'--{k}' for k in ('telem', 'study', 'playtest', 'agent', 'guard') if flags.get(k)] +
            (['--owner-test'] if flags.get('owner_test') else []) +
            ['--opt', flags.get('opt', 'O2'), '--cave-size', hex(manifest['cave_size'])])

def flavour(telem, study, playtest=False, agent=False):
    return ('ptagent' if playtest and agent else 'study' if telem and study else 'telem' if telem else
            'playtest' if playtest else 'release')

def c_defines(telem, playtest=False, agent=False, study=False):
    """the C module's -D list per flavour (release: none). ptagent = PLAYTEST + TELEM + PTAGENT .
    """
    defs = ('TELEM', 'PLAYTEST', 'PTAGENT') if playtest and agent else ('TELEM', 'FLIGHTREC') if telem else ('PLAYTEST',) if playtest else ()
    return defs + (('TICKSTUDY',) if study else ())

def emu_stub_area():
    """(lo, hi) of the emulator's kernel-stub / return-sentinel area: EMU_STUB in the shared test harness
    (tests/emu_res.py, the only place it is defined). None if the harness is missing."""
    try: m = re.search(r'^EMU_STUB = (0x[0-9A-Fa-f]+)', open(os.path.join(ROOT, 'tests', 'emu_res.py')).read(), re.M)
    except OSError: return None
    return (int(m.group(1), 16), int(m.group(1), 16) + 0x10000) if m else None

def git(*args):
    r = subprocess.run(['git', '-C', ROOT] + list(args), capture_output=True, text=True)
    return r.stdout.rstrip() if r.returncode == 0 else None

def first_line(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout.split('\n')[0].strip()

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('tag')
    ap.add_argument('--opt', choices=OPT_LEVELS, help='C optimization (default O2, or legacy H720_COPT); appends level to tag')
    ap.add_argument('--cave-size', type=lambda x: int(x, 0), default=None, help='default: per-flavour / optimization cave table')
    ap.add_argument('--image-size', default='exact', choices=['exact', 'xploder'])
    ap.add_argument('--src', default=os.path.join(ROOT, 'src', 'halo720.asm'))
    ap.add_argument('--out', default=None)
    ap.add_argument('--telem', action='store_true', help='debug build: telemetry streamer + CPU slow-down (TELEM)')
    ap.add_argument('--guard', action='store_true', help='with --telem: canaries, poison on free and nesting assertions')
    ap.add_argument('--study', action='store_true', help='with --telem: the gov10f tick-study RDTSC thunks (63_tick_study.asm; they break the profiler\'s stack walk)')
    ap.add_argument('--playtest', action='store_true', help='playtest build: release + bug snapshots / crash capture (PLAYTEST, design PT1)')
    ap.add_argument('--agent', action='store_true', help='with --playtest: AGENT-ONLY test build = playtest + the full telem set (network agent for tools/hw.py). NEVER give to testers; the tag must contain "pta"')
    ap.add_argument('--owner-test', action='store_true', help='with --playtest / --telem: OWNER A/B build (OWNERTEST: the owner pad switches); tag ends in "o" before the flavour suffix')
    ap.add_argument('--dirty', action='store_true', help='allow building from a dirty tree / outside git (local experiments only)')
    ap.add_argument('--force', action='store_true', help='overwrite an existing output xbe (+ .map .syms .nm .json)')
    a = ap.parse_args()
    try:
        opt = optimization(a.opt)
        a.tag = opt_tag(a.tag, opt if a.opt is not None or opt != 'O2' else None)
    except ValueError as e: ap.error(str(e))
    if a.playtest and (a.telem or a.study): ap.error('--playtest is a release-based flavour: not with --telem / --study')
    if 'pta' in a.tag and not a.agent: ap.error('the tag contains "pta", reserved for --playtest --agent builds (agent-only, never shipped)')
    if a.agent and not a.playtest: ap.error('--agent is a modifier of --playtest (the agent-only playtest build)')
    if a.agent and 'pta' not in a.tag: ap.error('--playtest --agent builds are agent-only: the tag must contain "pta" (e.g. v2.15-pta1)')
    if a.guard and not a.telem: ap.error('--guard requires --telem')
    if a.owner_test and not (a.playtest or a.telem): ap.error('--owner-test is a dev-flavour option (--playtest or --telem): never release')
    if a.owner_test and not OWNER_TAG.search(a.tag): ap.error('--owner-test builds need a tag ending in "o" before the flavour suffix (e.g. t215co, t215cop)')
    src = os.path.abspath(a.src)
    commit = git('rev-parse', 'HEAD'); status = git('status', '--porcelain')   # git snapshot, taken once
    describe = git('describe', '--always', '--dirty')
    if commit is None: why = 'not a git repo'
    elif status is None or status: why = 'working tree is dirty:\n' + (status or '(git status failed)')
    elif git('ls-files', '--error-unmatch', '--', src) is None: why = '--src %s is not a tracked file of this repo' % src
    else: why = None
    dirty = why is not None
    if dirty and not a.dirty:
        sys.exit('refusing to build: ' + why + '\ncommit first, or pass --dirty for a local experiment (never deploy it)')
    bdir = os.path.join(ROOT, 'builds'); os.makedirs(bdir, exist_ok=True)
    out = os.path.abspath(a.out or os.path.join(bdir, a.tag + '.xbe'))
    stem = os.path.splitext(out)[0]
    finals = {e: stem + '.' + e for e in ('map', 'syms', 'nm', 'json')}; finals['xbe'] = out   # install order: xbe last
    hit = [f for f in finals.values() if os.path.exists(f)]
    if hit and not a.force:
        sys.exit('refusing to overwrite %s: tags are never reused (--force to overwrite)' % ', '.join(hit))
    if a.cave_size is None: a.cave_size = cave_size(flavour(a.telem, a.study, a.playtest, a.agent), opt)
    stock = open(os.path.join(ROOT, 'base', 'defaultHaloCE.xbe'), 'rb').read()
    base_sha = hashlib.sha256(stock).hexdigest()
    assert base_sha == STOCK_SHA, 'base xbe is not stock NTSC 1.0'
    x, info = add_section(stock, '.cave', a.cave_size, 7, a.image_size)
    image_end = info['va'] + info['vs']                        # includes XBE page rounding for --cave-size
    print('optimization -%s; image end 0x%x vs HW-checked 0x%x (%+d bytes)' %
          (opt, image_end, HW_IMAGE_END, image_end - HW_IMAGE_END))
    if image_end > HW_IMAGE_END:
        print('WARNING: image exceeds the HW-checked page-table limit; task-008 page-table check required on the console')
    x = bytearray(x)
    assert info['va'] == ORG, 'cave VA 0x%x != ORG 0x%x' % (info['va'], ORG)
    x[0x124] &= ~0x4 & 0xFF                                   # InitFlags 0x05 -> 0x01
    hook_off = 0x1000 + HOOK_VA - 0x11000                     # .text: va 0x11000 raw 0x1000
    assert x[hook_off:hook_off + 5] == HOOK_ORIG
    x[hook_off + 1:hook_off + 5] = struct.pack('<i', ORG - (HOOK_VA + 5))
    import build_c
    with tempfile.TemporaryDirectory(prefix='h720-') as t:
        gen = os.path.join(t, 'gen')                          # src/occ.c -> <t>/gen (per run)
        cdef = c_defines(a.telem, a.playtest, a.agent, a.study) + (('GUARD',) if a.guard else ()) + (('OWNERTEST',) if a.owner_test else ())
        build_c.build(gen, defines=cdef, max_size=a.cave_size - build_c.occ_off(cdef), opt=opt)
        w = os.path.join(t, 'wrap.asm'); b = os.path.join(t, 'cave.bin')
        tmp = {e: os.path.join(t, 'out.' + e) for e in finals}
        open(w, 'w').write('%%define BUILD_TAG \'%s\'\n%%define CAVE_SIZE 0x%x\n%%define CAVE_SIZE_REL 0x%x\n%s[map symbols %s]\n%%include "%s"\n' % (a.tag, a.cave_size, cave_size('release', opt), ('%define GUARD 1\n' if a.guard else '') + ('%define TELEM 1\n' if a.telem or a.agent else '') + ('%define TICKSTUDY 1\n' if a.study else '') + ('%define PLAYTEST 1\n' if a.playtest else '') + ('%define PTAGENT 1\n' if a.agent else '') + ('%define OWNERTEST 1\n' if a.owner_test else ''), tmp['map'].replace('\\', '/'),
                                                               src.replace('\\', '/')))
        subprocess.check_call(['nasm', '-f', 'bin', '-I', t + '/', '-I', os.path.dirname(src) + '/',
                               '-o', b, w], cwd=t)
        cave = open(b, 'rb').read()
        m = re.search(r'^\s*([0-9A-Fa-f]+)\s+[0-9A-Fa-f]+\s+asm_end\s*$', open(tmp['map']).read(), re.M)   # end of the asm part
        asm_used = int(m.group(1), 16) - ORG if m else 0
        if len(cave) > info['rs']:
            sys.exit('cave overflow: 0x%x > 0x%x' % (len(cave), info['rs']))
        x[info['raw']:info['raw'] + len(cave)] = cave
        open(tmp['xbe'], 'wb').write(x)
        shutil.copy(os.path.join(gen, 'occ_syms.inc'), tmp['syms'])   # C symbols of THIS build (tests)
        try:                                                # all C symbols incl. statics (profiler attribution)
            r = subprocess.run(['nm', '-n', os.path.join(gen, 'occ.elf')], capture_output=True, text=True)
            if r.returncode == 0: open(tmp['nm'], 'w').write(r.stdout)
        except Exception: pass
        occ_size = os.path.getsize(os.path.join(gen, 'occ.bin'))
        out_sha = hashlib.sha256(x).hexdigest()
        man = {'tag': a.tag, 'commit': commit, 'describe': describe, 'dirty': dirty,
               'flags': {'telem': a.telem, 'guard': a.guard, 'study': a.study, 'playtest': a.playtest, 'agent': a.agent, 'owner_test': a.owner_test, 'flavour': flavour(a.telem, a.study, a.playtest, a.agent), 'cave_size': '0x%x' % a.cave_size, 'image_size': a.image_size,
                         'opt': opt, 'src': src.replace('\\', '/'), 'out': out.replace('\\', '/'), 'force': a.force, 'allow_dirty': a.dirty},
               'toolchain': {'nasm': first_line(['nasm', '-v']), 'gcc': first_line(['gcc', '--version']),
                             'ld': first_line(['ld', '--version'])},
               'base_sha256': base_sha, 'xbe_sha256': out_sha,
               'cave_used': len(cave), 'asm_used': asm_used, 'cave_size': info['rs'], 'occ_size': occ_size,
               'image_end': image_end, 'hw_checked_image_end': HW_IMAGE_END,
               'built_utc': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
        if a.telem:
            from fr_imports import IMPORTS
            man['flight_recorder_imports'] = IMPORTS
        open(tmp['json'], 'w').write(json.dumps(man, indent=2) + '\n')
        parts = {e: '%s.%d.part' % (f, os.getpid()) for e, f in finals.items()}
        try:                                                # copy next to the targets, then rename into place, xbe last
            for e in finals:
                if os.path.exists(tmp[e]): shutil.copyfile(tmp[e], parts[e])
            for e, f in finals.items():
                if os.path.exists(parts[e]): os.replace(parts[e], f)
                elif os.path.exists(f): os.remove(f)        # stale companion of an older build (--force)
        finally:
            for p in parts.values():
                if os.path.exists(p): os.remove(p)
    print('commit %s%s' % (commit, ' (DIRTY)' if dirty else ''))
    print('%s  sha256 %s' % (out, out_sha))
    stubs = emu_stub_area()                                 # the emulator loads the whole cave: none of it may reach the stubs
    if stubs and ORG + info['rs'] > stubs[0]:
        print('WARNING: cave ends at 0x%x (C module 0x%x-0x%x): the emulator tests put kernel stubs at 0x%x-0x%x '
              '(EMU_STUB, tests/emu_res.py); move them' % (ORG + info['rs'], ORG + build_c.occ_off(cdef),
                                                          ORG + build_c.occ_off(cdef) + occ_size, stubs[0], stubs[1] - 1))
    print('cave 0x%x/0x%x bytes used (%.1f%%), VA 0x%x file 0x%x' % (
        len(cave), info['rs'], 100.0 * len(cave) / info['rs'], info['va'], info['raw']))
    print('asm part 0x%x of OCC_OFF 0x%x (0x%x free); C module 0x%x (0x%x free to the cave end)' % (
        asm_used, build_c.occ_off(cdef), build_c.occ_off(cdef) - asm_used, occ_size, info['rs'] - build_c.occ_off(cdef) - occ_size))

if __name__ == '__main__':
    main()
