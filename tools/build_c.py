#!/usr/bin/env python3
"""build_c.py - the C module build, now a shim (D-proc-81, #48 048h): the builder is Rust (gate/crates/build, cmod.rs).
It keeps the Python callers' API (check_isa, packet_check, rules_gate, codemap_html, the emulator helpers); each value
is asked of `h720-build --info` / `--c-module` with this module's CC and COPT (a caller may set them).
usage: python3 tools/build_c.py <gen dir>"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build import ask
CC = os.environ.get('H720_CC', 'gcc'); COPT = os.environ.get('H720_COPT', '-O2'); OCC_MAX = 0x24000
def _ask(*a, opt=None): return ask(*a, '--cc', CC, '--copt', COPT, *(['--opt', opt] if opt else []))
_I = _ask('--info'); ORG, STRICT, LAYER_SRC, INT_ONLY = _I['org'], _I['strict'], _I['layer_src'], _I['int_only']
def occ_off(defines=()): return _ask('--info', '--defines', ','.join(defines))['occ_off']
def cflags(opt=None): return _ask('--info', opt=opt)['cflags']
def layer_flags(rel, defines=(), opt=None): return _ask('--info', '--defines', ','.join(defines), opt=opt)['layer_flags'][rel]
def build(gen, defines=(), max_size=OCC_MAX, opt=None):
    r = _ask('--c-module', gen, '--defines', ','.join(defines), '--max-size', max_size, opt=opt)
    return r['bin'], r['size']
if __name__ == '__main__':
    if len(sys.argv) != 2: sys.exit(__doc__)
    b, n = build(sys.argv[1]); print(b, hex(n))
