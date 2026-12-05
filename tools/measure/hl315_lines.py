#!/usr/bin/env python3
"""hl315_lines.py TAG - #315: the source line table of a build (builds/TAG.lines), for the profiler's file:line attribution (WSL; the job reads the file on the PC).

The build installs only .nm (function addresses); the line table needs the same C module compiled with `-g1` (H720_CEXTRA, no change to the code: gcc's -g1 only adds
debug sections). So: the C module of builds/TAG.json's flavour is built again with -g1 into a scratch directory, its symbol table must equal builds/TAG.nm line for line (a
mismatch = another tree / flags: refused), and `objdump --dwarf=decodedline` becomes builds/TAG.lines (one `addr file line` per row, hex addresses).
Run it from the worktree the build was made from (same commit, clean), with H720_HL=1 in the environment for an H720_HL build.  usage: python3 tools/measure/hl315_lines.py TAG [--out FILE]"""
import argparse, json, os, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import build as B
import deploy_safety as DS

DEFS = {'telem': ['TELEM', 'FLIGHTREC'], 'study': ['TELEM', 'FLIGHTREC', 'TICKSTUDY'], 'ptagent': ['TELEM', 'PLAYTEST', 'PTAGENT'], 'playtest': ['PLAYTEST'], 'release': []}


def defines_of(man):
    d = list(DEFS[man['flags']['flavour']])
    if man['flags']['flavour'] in ('telem', 'study') and os.environ.get('H720_HL') == '1': d.append('HLPROF')       # the opt-in #315 build (flavour.rs)
    if man['flags'].get('guard'): d.append('GUARD')
    if man['flags'].get('owner_test'): d.append('OWNERTEST')
    if man['flags'].get('dbg_stats'): d.append('PFDBG')
    return d


def nm_rows(text):
    return [(p[0], p[2]) for p in (l.split() for l in text.splitlines()) if len(p) == 3]


def lines_tsv(dump):
    """objdump --dwarf=decodedline -> 'addr file line' text (end_sequence rows and the header lines dropped)"""
    import re
    out = []
    for ln in dump.splitlines():
        m = re.match(r'^(\S+)\s+(\d+)\s+0x([0-9a-fA-F]+)\b', ln)
        if m: out.append('%s %s %s' % (m.group(3), m.group(1), m.group(2)))
    return '\n'.join(out) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('tag'); ap.add_argument('--out')
    a = ap.parse_args(argv)
    man = json.load(open(os.path.join(ROOT, 'builds', a.tag + '.json')))
    gen = tempfile.mkdtemp(prefix='h720-lines-')
    try:
        env = dict(os.environ); env['H720_CEXTRA'] = '-g1'
        opt = man['flags'].get('opt', 'O2')
        cmd = B.CLI + ['--c-module', gen, '--defines', ','.join(defines_of(man)), '--max-size', '0x400000', '--opt', opt]
        r = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, creationflags=DS.win_flags())
        if r.returncode: sys.exit('the -g1 build failed:\n' + r.stderr[-800:])
        elf = os.path.join(gen, 'occ.elf')
        mine = subprocess.run(['nm', '-n', elf], stdout=subprocess.PIPE, text=True, check=True, creationflags=DS.win_flags()).stdout
        want = open(os.path.join(ROOT, 'builds', a.tag + '.nm')).read()
        if nm_rows(mine) != nm_rows(want):
            bad = [(x, y) for x, y in zip(nm_rows(mine), nm_rows(want)) if x != y][:3]
            sys.exit('the -g1 build does not match builds/%s.nm (%d vs %d symbols; first differences %s): another commit or flags' % (a.tag, len(nm_rows(mine)), len(nm_rows(want)), bad))
        dump = subprocess.run(['objdump', '--dwarf=decodedline', elf], stdout=subprocess.PIPE, text=True, check=True, creationflags=DS.win_flags()).stdout
        out = a.out or os.path.join(ROOT, 'builds', a.tag + '.lines')
        open(out, 'w').write(lines_tsv(dump))
        print('wrote %s (%d rows)' % (out, lines_tsv(dump).count('\n')))
    finally:
        shutil.rmtree(gen, ignore_errors=True)


if __name__ == '__main__':
    main()
