#!/usr/bin/env python3
"""#244 (D-arch-64): Halo keeps FIVE Z: cache slots instead of six. The four single-byte static patches in src/asm/11_patch_table.asm, run through the
real apply_static_patches of the build (no stub, no re-implementation): each site holds the stock byte before, the new value after, the opcode around it
is untouched, the record in the real table carries the stock byte as its original and the new value, a second application changes nothing, and a site
whose byte is neither (a different build) is refused and counted, never written. The mod's own 5-slot model of Z: (fsx.c fz_slots) is tested in
emu_gpu.py (SEAM section, '244 ...').
usage: emu_zslots.py build.xbe build.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
fails = []
def check(name, ok, info=''):
    print('  %-96s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
# (byte address, stock, new, instruction start, whole instruction in stock, what)
SITES = ((0x32F74, 0x05, 0x04, 0x32F73, '', 'zcache_pick_slot: mov ebp,5 -> 4 (MP range end: slots 3-4)'),
         (0x330A0, 0x06, 0x05, 0x3309D, '', 'zcache_find_slot: cmp si,6 -> 5 (name lookup over 5 slots)'),
         (0x3376F, 0x06, 0x05, 0x3376C, '', 'zcache_boot_create: cmp di,6 -> 5 (create loop over 5 slots)'),
         (0x335AB, 0x06, 0x04, 0x335AA, '', 'zcache_boot_create: mov eax,6 -> 4 (the boot delete starts at cache005)'))
CODE = {0x32F73: bytes.fromhex('bd05000000'), 0x3309D: bytes.fromhex('6683fe06'), 0x3376C: bytes.fromhex('6683ff06'), 0x335AA: bytes.fromhex('b806000000')}
def table():                                           # the real static_patch_table of the build: addr -> (orig, new)
    p, out = S['static_patch_table'], {}
    while True:
        a = E.r32(p)
        if a == 0: return out
        n = struct.unpack('<H', E.mem(p + 4, 2))[0]
        out[a] = (E.mem(p + 6, n), E.mem(p + 6 + n, n)); p += 6 + 2 * n
print('== before: the stock bytes')
for a, o, n, ins, _, what in SITES:
    check('0x%X holds the stock byte 0x%02X (%s)' % (a, o, what), E.mem(a, 1)[0] == o and E.mem(ins, len(CODE[ins])) == CODE[ins], E.mem(ins, 5).hex())
T = table()
for a, o, n, ins, _, what in SITES:
    check('real table record for 0x%X: original [%02X], new [%02X]' % (a, o, n), T.get(a) == (bytes([o]), bytes([n])), T.get(a))
stockf = os.path.join(os.path.dirname(__file__), '..', 'base', 'defaultHaloCE.xbe')
if os.path.exists(stockf):
    from xbe_info import parse as _P
    _D0 = open(stockf, 'rb').read(); _, _, _s0 = _P(stockf)
    def stockbyte(a):
        for x in _s0:
            if x['va'] <= a < x['va'] + x['rs']: return _D0[x['ra'] + a - x['va']]
    check('the original byte of every site is the byte of the stock xbe (base/defaultHaloCE.xbe)', all(stockbyte(a) == o for a, o, *_ in SITES), [hex(stockbyte(a) or 0) for a, *_ in SITES])
else: print('  (base/defaultHaloCE.xbe not present: stock-file comparison skipped)')
print('== apply_static_patches')
E.w32(S['static_patch_mismatches'], 0); E.call(S['apply_static_patches'])
check('no mismatch counted', E.r32(S['static_patch_mismatches']) == 0, E.r32(S['static_patch_mismatches']))
for a, o, n, ins, _, what in SITES:
    exp = bytearray(CODE[ins]); exp[a - ins] = n
    check('0x%X is now 0x%02X, the rest of the instruction is unchanged' % (a, n), E.mem(a, 1)[0] == n and E.mem(ins, len(exp)) == bytes(exp), E.mem(ins, len(exp)).hex())
snap = [E.mem(a, 1) for a, *_ in SITES]
E.w32(S['static_patch_mismatches'], 0); E.call(S['apply_static_patches'])
B = E.r32(S['static_patch_mismatches'])      # a re-run counts the other, order-dependent records of the table (hooks that rewrite earlier ones); our four never add to it
check('applied twice: our four bytes are unchanged (idempotent)', [E.mem(a, 1) for a, *_ in SITES] == snap)
print('== a site that is neither the stock byte nor the new one is refused (a re-run alone counts %d for other records)' % B)
for a, o, n, ins, _, what in SITES:
    E.mu.mem_write(a, b'\x77'); E.w32(S['static_patch_mismatches'], 0); E.call(S['apply_static_patches'])
    check('0x%X = 0x77: left alone, exactly one more mismatch counted' % a, E.mem(a, 1) == b'\x77' and E.r32(S['static_patch_mismatches']) == B + 1, (E.mem(a, 1).hex(), E.r32(S['static_patch_mismatches']), B))
    E.mu.mem_write(a, bytes([o])); E.w32(S['static_patch_mismatches'], 0); E.call(S['apply_static_patches'])
    check('0x%X back to the stock byte: patched again, no extra mismatch' % a, E.mem(a, 1)[0] == n and E.r32(S['static_patch_mismatches']) == B)
print('\n%s' % ('ALL OK' if not fails else 'FAILED: %s' % fails))
sys.exit(1 if fails else 0)
