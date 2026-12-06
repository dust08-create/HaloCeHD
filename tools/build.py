#!/usr/bin/env python3
"""build.py - the Halo 720p mod build, now a shim (D-proc-81, #48 048h): the build is Rust, gate/crates/build
(`h720-build`, docs/modules/build.md). Run as a script it execs that with the same argv (`python3 tools/build.py -h`
lists the flags); imported, ask() / info() / isa_flags() return its JSON answers.
Not pooled itself (#362): see docs/modules/tooling.md; wrap a direct build in `python3 tools/cpu_slots.py run -- python3 tools/build.py ...`."""
import json, os, shutil, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLI = [shutil.which('cargo') or os.path.expanduser('~/.cargo/bin/cargo' + ('.exe' if os.name == 'nt' else '')), 'run', '-q', '--release', '--manifest-path',
       os.path.join(ROOT, 'gate', 'Cargo.toml'), '-p', 'build', '--bin', 'h720-build', '--', '--root', ROOT]
OPT_LEVELS = ('O2', 'Os', 'O3')
def ask(*argv):
    """`h720-build ARGV`'s JSON answer (its diagnostics pass through on stderr): exits with its code when it fails,
    ValueError when it refuses a level or a tag"""
    r = subprocess.run(CLI + [str(x) for x in argv], stdout=subprocess.PIPE, text=True)
    if r.returncode: sys.exit(r.returncode)  # its one-line message is on stderr already
    answer = json.loads(r.stdout)
    if 'error' in answer: raise ValueError(answer['error'])
    return answer
def info(*flags): return ask('--info', *flags)        # level, tag, flavour, -D list, OCC_OFF, caves, C flags ...
def isa_flags(manifest): return ask('--isa-flags', json.dumps(manifest))['flags']
if __name__ == '__main__':
    if os.name == 'nt': sys.exit(subprocess.call(CLI + sys.argv[1:]))   # Windows has no exec: os.execv would return at once and lose the exit status (#393)
    os.execv(CLI[0], CLI + sys.argv[1:])
