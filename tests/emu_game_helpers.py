#!/usr/bin/env python3
"""Task 092: real retail memmove ABI and ip_copy bit preservation (no kernel stubs).
Usage: python3 tests/emu_game_helpers.py build.xbe
Also run emu_interp.py for the snapshot / blend / restore integration.
"""
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import build_c
from xbe_info import parse
from unicorn import Uc, UC_ARCH_X86, UC_MODE_32
from unicorn.x86_const import *


def main():
    asm = (ROOT / 'src/asm/00_header.asm').read_text()
    hdr = (ROOT / 'src/game_helpers.h').read_text()
    addr = int(re.search(r'%define STOCK_MEMMOVE\s+(0x[\dA-Fa-f]+)', asm)[1], 16)
    assert addr == int(re.search(r'\)\s*(0x[\dA-Fa-f]+)', hdr)[1], 16)
    # Compile the actual inline helper so the byte-count conversion and C ABI
    # are exercised, not just a test-side reimplementation of the call.
    src = (ROOT / 'src/interp.c').read_text()
    helper = src[src.index('static inline void ip_copy('):]
    helper = helper[:helper.index('\n}') + 2]
    with tempfile.TemporaryDirectory(prefix='gr92-copy-') as td:
        td = Path(td)
        (td / 'copy.c').write_text('typedef unsigned int u32;\n#include "game_helpers.h"\n' + helper +
                                  '\nvoid copy(float *d, const float *s, u32 n) { ip_copy(d,s,n); }\n')
        subprocess.run([build_c.CC] + build_c.cflags() + ['-I', str(ROOT / 'src'), '-c',
                       str(td / 'copy.c'), '-o', str(td / 'copy.o')], check=True)
        subprocess.run(['ld', '-m', 'elf_i386', '-Ttext', '0x480000', '-e', 'copy',
                        '-o', str(td / 'copy.elf'), str(td / 'copy.o')], check=True)
        subprocess.run(['objcopy', '-O', 'binary', '--only-section=.text', str(td / 'copy.elf'),
                        str(td / 'copy.bin')], check=True)
        wrapper = (td / 'copy.bin').read_bytes()
        symbols = {q[2]: int(q[0], 16) for line in subprocess.check_output(['nm', str(td / 'copy.elf')], text=True).splitlines()
                   if len(q := line.split()) == 3}

    data, _, sections = parse(sys.argv[1])
    mu = Uc(UC_ARCH_X86, UC_MODE_32)
    mu.mem_map(0x10000, 0x500000)
    for s in sections:
        mu.mem_write(s['va'], data[s['ra']:s['ra'] + s['rs']])
    mu.mem_write(0x480000, wrapper)
    ret, stack = 0x4FFFF0, 0x50F000
    preserved = {UC_X86_REG_EBX: 0x13579, UC_X86_REG_EBP: 0x24680,
                 UC_X86_REG_ESI: 0x12345, UC_X86_REG_EDI: 0x98765}
    simd = {UC_X86_REG_XMM0 + i: ((i + 1) * 0x102030405060708090A0B0C0D0E0F00) for i in range(8)}
    fp = {UC_X86_REG_FPCW: 0x37F, UC_X86_REG_FPSW: 0,
          UC_X86_REG_FPTAG: 0xFFFF, UC_X86_REG_MXCSR: 0x1F80}
    fp.update({UC_X86_REG_FP0 + i: (0x923456789ABCDEF0 + i, 0x3FFF) for i in range(8)})
    cases = 0

    def call(entry, dst, src, count):
        nonlocal cases
        mu.mem_write(stack - 16, struct.pack('<4I', ret, dst, src, count))
        mu.reg_write(UC_X86_REG_ESP, stack - 16)
        mu.reg_write(UC_X86_REG_EFLAGS, 2)  # cdecl requires DF clear
        for reg, value in {**preserved, **simd, **fp}.items():
            mu.reg_write(reg, value)
        before = {reg: mu.reg_read(reg) for reg in fp}
        mu.emu_start(entry, ret, count=1000000)
        assert mu.reg_read(UC_X86_REG_EIP) == ret, 'did not return'
        assert mu.reg_read(UC_X86_REG_ESP) == stack - 12, 'cdecl stack cleanup'
        for reg, value in {**preserved, **simd, **before}.items():
            assert mu.reg_read(reg) == value, ('clobbered register', reg)
        assert not mu.reg_read(UC_X86_REG_EFLAGS) & 0x400, 'DF left set'
        cases += 1

    # Finite floats, signed zero, infinities, signalling / quiet NaNs, subnormals:
    # copies must not interpret any of these bit patterns as FP operations.
    bits = [0, 0x80000000, 0x3F800000, 0x7F800000, 0xFF800000,
            0x7FC12345, 0x7F812345, 1, 0x807FFFFF]
    payload = struct.pack('<9I', *bits) * 200
    for n in [0, 1, 2, 3, 4, 5, 7, 8, 9, 10, 13, 16, 31, 32, 33, 127, 128, 1664]:
        for sa in range(4):
            for da in range(4):
                src, dst = 0x490080 + sa, 0x494080 + da
                mu.mem_write(src, payload)
                mu.mem_write(dst - 8, b'\xA5' * (n * 4 + 16))
                call(symbols['copy'], dst, src, n)
                assert bytes(mu.mem_read(dst - 8, n * 4 + 16)) == b'\xA5' * 8 + payload[:n * 4] + b'\xA5' * 8
    # No dereference for a zero count, including unmapped pointers.
    call(symbols['copy'], 0, 0, 0)
    # Stock returns dst and restores DF even on its backward-copy branch.
    for n in [0, 1, 2, 3, 4, 7, 8, 31, 32, 33, 65, 513]:
        for delta in [-7, -1, 0, 1, 7]:
            src = 0x490080
            original = bytes(range(256)) * 3
            mu.mem_write(src - 16, original)
            expected = bytearray(original)
            expected[16 + delta:16 + delta + n] = original[16:16 + n]
            call(addr, src + delta, src, n)
            assert mu.reg_read(UC_X86_REG_EAX) == src + delta
            assert bytes(mu.mem_read(src - 16, len(original))) == expected
    print(f'ALL OK: {cases} real-stock copy cases; C byte counts, guards, cdecl, nonvolatile / FP / SSE registers, DF')


if __name__ == '__main__':
    main()
