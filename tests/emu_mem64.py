#!/usr/bin/env python3
"""Task 107: stock 64 MB memory simulation (mem64.c) against a modelled kernel page allocator.
The cave's real code runs (m64_boot, fr_pool_alloc / fr_contig_alloc, the counting import wrappers, m64_sample's probe,
m64_kbc, se_budget, m64_ini_put, fb_pool_init); the kernel is a Python model of 32768 physical pages (128 MB) with the
kernel / image pages in use low and the kernel's own pages at the top of 128 MB.
Release / playtest / ptagent: no mem64 symbol at all (FLIGHTREC only). usage: emu_mem64.py build.xbe build.map
"""
import os, re, struct, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for line in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', line)
    if m: S[m[1]] = int(m[2], 16)
fails = []
def check(name, ok, info=''):
    print('  %-86s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
if 'OCC_m64_boot' not in S:
    check('no mem64 code, data, ini key or FB-pool branch outside FLIGHTREC builds',
          not any('m64' in k for k in S))
    print('FAILED' if fails else 'ALL OK'); sys.exit(bool(fails))

PAGES, BUDGET = 32768, 16384
class Kernel:
    """physical pages: 0 free, 1 used; contiguous allocations are searched top-down (as the Xbox kernel)"""
    def __init__(s, total=PAGES):
        s.total = total; s.pg = bytearray(total); s.blocks = {}; s.fail_over = None
    def use(s, a, n): s.pg[a:a + n] = b'\x01' * n
    def free_pages(s): return s.pg.count(0)
    def contig(s, n, lo, hi):
        if s.fail_over is not None and n > s.fail_over: return 0
        np_ = (n + 0xFFF) >> 12; lo_p = lo >> 12; hi_p = min(hi >> 12, s.total - 1)
        top = hi_p - np_ + 1
        while top >= lo_p:
            run = s.pg[top:top + np_]
            if 1 not in run:
                s.use(top, np_); va = 0x80000000 | (top << 12); s.blocks[va] = (top, np_); return va
            top = top + run.index(1) - np_         # the next window must end below the lowest used page of this one
        return 0
    def free(s, va):
        top, np_ = s.blocks.pop(va); s.pg[top:top + np_] = b'\x00' * np_
    def largest(s, hi=0x07FFAFFF):
        best = cur = 0
        for p in range(0, (hi >> 12) + 1):
            cur = cur + 1 if not s.pg[p] else 0; best = max(best, cur)
        return best

K = Kernel()
K.use(0, 2000)                    # kernel + XAPI + the image (incl. the dev cave's extra pages) + early heap, low
K.use(PAGES - 48, 48)             # the kernel's own pages at the top of 128 MB (PFN database / NV2A instance memory)
EARLY_USED = K.pg.count(1)
DEV_IMG = 0x38000                 # CAVE_SIZE - CAVE_SIZE_REL (bytes)

stub = EMU_STUB + 0xD400
def slot(addr, name, n, fn):
    global stub
    E.w32(addr, stub); E.stubs[stub] = (name, n, fn); stub += 0x10
slot(0x1D6728, 'MmAllocateContiguousMemoryEx', 5, lambda a: K.contig(a[0], a[1], a[2]))
slot(0x1D66DC, 'MmFreeContiguousMemory', 1, lambda a: K.free(a[0]))
slot(0x1D66A0, 'ExAllocatePool', 1, lambda a: K.contig(a[0], 0, 0x07FFAFFF))
slot(0x1D677C, 'ExFreePool', 1, lambda a: K.free(a[0]))
slot(0x1D66D4, 'MmAllocateContiguousMemory', 1, lambda a: K.contig(a[0], 0, 0x03FFAFFF))
vm_calls = []
def vm(a):
    vm_calls.append(a); return 0xC0000017 if a[3] & 0x1000 and K.fail_over is not None else 0
slot(0x1D6688, 'NtAllocateVirtualMemory', 5, vm)
vfree_fail = [False]
slot(0x1D668C, 'NtFreeVirtualMemory', 3, lambda a: 0xC0000018 if vfree_fail[0] else 0)
slot(0x1D67DC, 'ExAllocatePoolWithTag', 2, lambda a: K.contig(a[0], 0, 0x07FFAFFF))
slot(0x1D6704, 'MmAllocateSystemMemory', 2, lambda a: K.contig(a[0], 0, 0x07FFAFFF))
slot(0x1D66FC, 'MmFreeSystemMemory', 2, lambda a: (K.free(a[0]), 0)[1])
def mmq(a):
    E.mu.mem_write(a[0] + 4, struct.pack('<2I', K.total, K.free_pages())); return 0
E.kx(181, 'MmQueryStatistics', 1, mmq)
E.kx(166, 'MmAllocateContiguousMemoryEx', 5, lambda a: K.contig(a[0], a[1], a[2]))      # dv_page_alloc (the KBC / crash page): the export, never the counted slot

def dv_live():
    """dv_mem (dv_mem.c) against the ledger's dev class (m64_lg, summed over the contiguous / pool / VM / system imports): the two are kept apart"""
    return E.r32(S['OCC_dv_mem']), sum(E.r32(S['OCC_m64_lg'] + 4 * ((imp * 3 + 2) * 2)) for imp in range(4))
def rd(n, i=None): return E.r32(S['OCC_' + n] + (4 * i if i is not None else 0))
def wr(n, v): E.w32(S['OCC_' + n], v)
def cfn(n, *args): E.call(S['OCC_' + n], args=args); return E.mu.reg_read(UC_X86_REG_EAX)
INI = 0x80F00000
def boot(text, dev_img=DEV_IMG):
    E.mu.mem_write(INI, text.encode() + b'\0'); return cfn('m64_boot', INI, dev_img)
NAMES = ['state', 'total_p', 'budget_p', 'avail_p', 'wall_kb', 'wall_up_kb', 'dev_kb', 'dev_peak_kb', 'mod_kb', 'mod_peak_kb',
         'free_max_kb', 'avail_min_kb', 'fail_contig', 'fail_pool', 'fail_vm', 'fail_mod', 'fail_dev', 'short_kb', 'slack',
         'boot_avail_p', 'dev_img_kb', 'bal_n', 'last_fail_sz', 'last_fail_ra', 'fb_kb', 'fail_stock', 'probe_n', 'free_min_kb',
         'samples', 'busy_skip']
def st(): return dict(zip(NAMES, struct.unpack('<%dI' % len(NAMES), E.mem(S['OCC_m64_st'], 4 * len(NAMES)))))
def held_pages(): return rd('m64_held') * 16
def game_seen():
    """what the game can use = free pages + pages in use by everything but dev memory and the wall"""
    dev_p = (rd('m64_dev_bytes') + 0xFFF) // 4096 + DEV_IMG // 4096
    return K.free_pages() + (K.pg.count(1) - held_pages() - dev_p)

# 1. off: no ini key -> nothing happens
r = boot('hang_s=10\r\nm64_count=0\r\n')
check('no mem64 key: m64_boot returns -1 (normal FB pool), no wall, slots untouched',
      r == 0xFFFFFFFF and rd('m64_on') == 0 and rd('m64_held') == 0 and K.pg.count(1) == EARLY_USED and E.r32(0x1D6728) == EMU_STUB + 0xD400)
# 2. a stock-RAM console: nothing to wall
K64 = K; K = Kernel(BUDGET); K.use(0, 2000)
r = boot('mem64=1\r\nm64_count=0\r\n')
check('mem64=1 on a 64 MB console: state 2 (already stock), no wall, -1', r == 0xFFFFFFFF and rd('m64_on') == 0 and st()['state'] == 2 and rd('m64_held') == 0)
K = K64

# 2b. task 141: the allocation ledger with the wall DOWN (ini m64_count, default on): charge on allocation, credit on free
LG_ALLOCS, LG_FREES, LG_UNK, LG_OVF, LG_LIVE_N, LG_TOT_LIVE, LG_TOT_PEAK, LG_VM_OVF, LG_FR_CONTIG, LG_FR_POOL, LG_FR_BAD, LG_MAXPROBE = range(24, 36)
CONTIG, POOL, VM, SYS, STOCK, MOD, DEV = 0, 1, 2, 3, 0, 1, 2
def lg(i): return E.r32(S['OCC_m64_lg'] + 4 * i)
def live(imp, cls): return lg((imp * 3 + cls) * 2)
def peak(imp, cls): return lg((imp * 3 + cls) * 2 + 1)
_stubs = {}
def stock_call(slot_addr, *args):          # stock code (below the cave): a fixed trampoline per slot that pushes its args and calls [slot]
    key = (slot_addr, len(args))
    if key not in _stubs:                  # (a fixed address per key: the emulator caches translated code, a rewrite would not be seen)
        at = 0x1100 + 0x40 * len(_stubs); n = len(args)
        E.mu.mem_write(at, bytes([0xFF, 0x74, 0x24, 4 * n]) * n + bytes([0xFF, 0x15]) + struct.pack('<I', slot_addr) + bytes([0xC3])); _stubs[key] = at
    E.call(_stubs[key], args=args); return E.mu.reg_read(UC_X86_REG_EAX)
check('before any hook: ledger and low-water are empty', lg(LG_ALLOCS) == 0 and st()['avail_min_kb'] == 0 and rd('m64_count') == 0)
r = boot('hang_s=10\r\n')                  # m64_count defaults to 1; no mem64 key: no wall
check('m64_count default on, no wall: boot returns -1, wall off, the ten import slots -> wrappers', r == 0xFFFFFFFF and rd('m64_on') == 0 and rd('m64_count') == 1 and
      [E.r32(a) for a in (0x1D6728, 0x1D66D4, 0x1D66A0, 0x1D6688, 0x1D66DC, 0x1D677C, 0x1D668C, 0x1D67DC, 0x1D6704, 0x1D66FC)] ==
      [S['OCC_' + n] for n in ('m64_w_cex', 'm64_w_contig', 'm64_w_pool', 'm64_w_vm', 'm64_w_free_contig', 'm64_w_free_pool', 'm64_w_free_vm', 'm64_w_pool_tag', 'm64_w_sys', 'm64_w_free_sys')])
f0 = K.free_pages()
va = stock_call(0x1D66D4, 0x5000)
check('stock MmAllocateContiguousMemory 0x5000: contiguous / stock live = peak = 0x5000, others 0',
      va and live(CONTIG, STOCK) == 0x5000 and peak(CONTIG, STOCK) == 0x5000 and live(CONTIG, MOD) == live(CONTIG, DEV) == live(POOL, STOCK) == 0 and lg(LG_TOT_LIVE) == 0x5000)
check('AvailablePages sampled inside the wrapper with the wall down: low-water = the free pages right after the allocation',
      st()['avail_min_kb'] == (f0 - 5) * 4 and rd('m64_on') == 0, '%d KB' % st()['avail_min_kb'])
stock_call(0x1D66DC, va)
check('stock free: live back to 0, peak kept, the block really freed', live(CONTIG, STOCK) == 0 and peak(CONTIG, STOCK) == 0x5000 and lg(LG_TOT_LIVE) == 0 and K.free_pages() == f0 and lg(LG_FREES) == 1)
va = stock_call(0x1D6728, 0x3000, 0, 0x03FFAFFF, 0x1000, 4)
check('stock MmAllocateContiguousMemoryEx 0x3000: charged to contiguous / stock; free credits it', va and live(CONTIG, STOCK) == 0x3000 and (stock_call(0x1D66DC, va) or 1) and live(CONTIG, STOCK) == 0)
# three classes at once: stock, mod (the cave, outside a dev scope) and dev (m64_dev)
vs = stock_call(0x1D66A0, 100); vm_ = cfn('m64_w_pool', 100); wr('m64_dev', 1); vd = cfn('m64_w_pool', 8192); wr('m64_dev', 0)
check('pool 100 B from stock, mod and dev callers: 112 / 112 / 8192 bytes in their own cells',
      vs and vm_ and vd and (live(POOL, STOCK), live(POOL, MOD), live(POOL, DEV)) == (112, 112, 8192) and lg(LG_TOT_LIVE) == 112 + 112 + 8192 and lg(LG_LIVE_N) == 3)
for v in (vs, vm_, vd): stock_call(0x1D677C, v)
check('freeing all three through ExFreePool: every cell back to 0, peaks kept, table empty, balance exact',
      all(live(POOL, c) == 0 for c in (STOCK, MOD, DEV)) and peak(POOL, DEV) == 8192 and lg(LG_TOT_LIVE) == 0 and lg(LG_LIVE_N) == 0 and lg(LG_UNK) == 0)
# a block allocated before the hooks (the kernel model directly): its free is counted as unknown, never credited
pre = K.contig(0x2000, 0, 0x03FFAFFF); live_b = lg(LG_TOT_LIVE)
stock_call(0x1D66DC, pre)
check('free of a block allocated before the hooks: counted unknown, nothing credited, the kernel free still happens',
      lg(LG_UNK) == 1 and lg(LG_TOT_LIVE) == live_b and pre not in K.blocks)
# VM: reserve (address space, no charge), commit (charged), partial decommit, release
P = 0x80F04000
def vmcall(fn, *a): E.call(S['OCC_' + fn], args=a)
def setvm(base, size): E.w32(P, base); E.w32(P + 4, size)
setvm(0x10000000, 0x100000); vmcall('m64_w_vm', P, 0, P + 4, 0x2000, 4)
check('NtAllocateVirtualMemory MEM_RESERVE: address space only, nothing charged', live(VM, MOD) == 0 and lg(LG_ALLOCS) >= 0)
setvm(0x10010000, 0x4000); vmcall('m64_w_vm', P, 0, P + 4, 0x1000, 4)
check('MEM_COMMIT 0x4000 inside the region: virtual / mod live 0x4000', live(VM, MOD) == 0x4000 and peak(VM, MOD) == 0x4000)
setvm(0x10010000, 0x1000); vmcall('m64_w_free_vm', P, P + 4, 0x4000)
check('MEM_DECOMMIT 0x1000: live 0x3000', live(VM, MOD) == 0x3000)
setvm(0x10000000, 0); vmcall('m64_w_free_vm', P, P + 4, 0x8000)
check('MEM_RELEASE of the region: live 0, peak 0x4000, region slot free', live(VM, MOD) == 0 and peak(VM, MOD) == 0x4000 and lg(LG_TOT_LIVE) == 0)
setvm(0x10000000, 0); vmcall('m64_w_free_vm', P, P + 4, 0x8000)
check('a release of a region the table does not know: unknown, nothing credited', lg(LG_UNK) == 2 and lg(LG_TOT_LIVE) == 0)
# the table: 2048 slots; blocks past that are not tracked (counted), their frees are unknown, and the balance still returns to 0
vas = [stock_call(0x1D66D4, 0x1000) for _ in range(2060)]
check('2060 live blocks: 2047 tracked (one slot stays empty so every probe ends), 13 overflow counted', all(vas) and lg(LG_OVF) == 13 and live(CONTIG, STOCK) == 2047 * 0x1000 and lg(LG_LIVE_N) == 2047)
unk0 = lg(LG_UNK)
for v in reversed(vas): stock_call(0x1D66DC, v)
check('freeing them all: live 0, table empty, 13 more unknown frees', live(CONTIG, STOCK) == 0 and lg(LG_LIVE_N) == 0 and lg(LG_UNK) == unk0 + 13 and K.pg.count(1) == EARLY_USED)
vas = [stock_call(0x1D66D4, 0x1000) for _ in range(300)]                          # tombstones are reused
for v in vas[::2]: stock_call(0x1D66DC, v)
vas2 = [stock_call(0x1D66D4, 0x1000) for _ in range(150)]
check('free / re-allocate with tombstones in the table: still exact', live(CONTIG, STOCK) == 300 * 0x1000 and lg(LG_LIVE_N) == 300)
for v in vas[1::2] + vas2: stock_call(0x1D66DC, v)
check('and back to 0 again', live(CONTIG, STOCK) == 0 and lg(LG_LIVE_N) == 0 and lg(LG_TOT_LIVE) == 0 and K.pg.count(1) == EARLY_USED)

# ExAllocatePoolWithTag / MmAllocateSystemMemory / MmFreeSystemMemory: no allocator hides in LG_UNK
unk0 = lg(LG_UNK)
vt = stock_call(0x1D67DC, 100, 0x74736574)
check('ExAllocatePoolWithTag 100 B from stock code: pool / stock 112 B', vt and live(POOL, STOCK) == 112)
stock_call(0x1D677C, vt)
vs_ = cfn('m64_w_sys', 0x6000, 4)
check('MmAllocateSystemMemory 0x6000 from the cave (mod): its own cell (import 3 / mod) 0x6000', vs_ and live(SYS, MOD) == 0x6000 and peak(SYS, MOD) == 0x6000)
stock_call(0x1D66FC, vs_, 0x6000)
check('MmFreeSystemMemory credits it: 0; pool back to 0; nothing counted unknown', live(SYS, MOD) == 0 and live(POOL, STOCK) == 0 and lg(LG_UNK) == unk0 and lg(LG_TOT_LIVE) == 0 and K.pg.count(1) == EARLY_USED)
# VM failure paths and the size-0 decommit (the mutants: a failed commit charged, a failed free credited, a size-0 decommit crediting 0)
R = 0x20000000
setvm(R, 0x100000); vmcall('m64_w_vm', P, 0, P + 4, 0x2000, 4)
setvm(R + 0x10000, 0x4000); vmcall('m64_w_vm', P, 0, P + 4, 0x1000, 4)
a0, v0 = lg(LG_ALLOCS), live(VM, MOD)
K.fail_over = 0x100000; fv = st()['fail_vm']
setvm(R + 0x20000, 0x2000); vmcall('m64_w_vm', P, 0, P + 4, 0x1000, 4)            # a commit the kernel refuses
check('a FAILED NtAllocateVirtualMemory commit is not charged (live and the alloc count unchanged), the failure is counted',
      v0 == 0x4000 and live(VM, MOD) == v0 and lg(LG_ALLOCS) == a0 and st()['fail_vm'] == fv + 1 and lg(LG_TOT_LIVE) == v0)
setvm(0x30000000, 0x3000); vmcall('m64_w_vm', P, 0, P + 4, 0x3000, 4)            # a refused reserve+commit of a NEW region: no region may appear
K.fail_over = None
setvm(0x30000000, 0); u0 = lg(LG_UNK); vmcall('m64_w_free_vm', P, P + 4, 0x8000)
check('... and a failed commit creates no region (a release of that base is unknown)', lg(LG_UNK) == u0 + 1 and live(VM, MOD) == v0)
vfree_fail[0] = True
setvm(R + 0x10000, 0x1000); vmcall('m64_w_free_vm', P, P + 4, 0x4000)            # a decommit the kernel refuses
f0_ = lg(LG_FREES)
check('a FAILED NtFreeVirtualMemory decommit is not credited', live(VM, MOD) == v0 and lg(LG_FREES) == f0_ and lg(LG_TOT_LIVE) == v0)
setvm(R, 0); vmcall('m64_w_free_vm', P, P + 4, 0x8000)                           # a release the kernel refuses
check('a FAILED NtFreeVirtualMemory release is not credited and the region stays', live(VM, MOD) == v0 and lg(LG_FREES) == f0_)
vfree_fail[0] = False
setvm(R + 0x10000, 0); vmcall('m64_w_free_vm', P, P + 4, 0x4000)                 # size 0: from the base to the end of the region
check('a size-0 decommit credits everything committed from its base (0x4000), not 0', live(VM, MOD) == 0 and lg(LG_TOT_LIVE) == 0)
setvm(R, 0); vmcall('m64_w_free_vm', P, P + 4, 0x8000)
check('the region releases cleanly afterwards (live 0)', live(VM, MOD) == 0 and lg(LG_TOT_LIVE) == 0)
# the hash table under churn: backward-shift deletion keeps every probe short and loses nothing
E.w32(S['OCC_m64_lg'] + 4 * LG_MAXPROBE, 0); E.w32(S['OCC_m64_st'] + 4 * NAMES.index('fail_vm'), 0)     # the saturation test above probed the whole table; the VM failures above are counted already
import random
rnd = random.Random(141); pool_ = [stock_call(0x1D66D4, 0x1000) for _ in range(1200)]; unk0 = lg(LG_UNK)
for _ in range(6000):
    i = rnd.randrange(len(pool_)); stock_call(0x1D66DC, pool_[i]); pool_[i] = stock_call(0x1D66D4, 0x1000 * rnd.choice((1, 1, 2, 3)))
check('6000 free / alloc cycles on 1200 live blocks: nothing lost (no unknown free), balance exact', all(pool_) and lg(LG_UNK) == unk0 and lg(LG_LIVE_N) == 1200)
check('the longest probe stayed short (no tombstone build-up: <= 40 slots at load 0.59)', lg(LG_MAXPROBE) <= 40, 'max probe %d' % lg(LG_MAXPROBE))
for v in pool_: stock_call(0x1D66DC, v)
check('and every block frees (live 0, table empty, unknown unchanged)', lg(LG_LIVE_N) == 0 and live(CONTIG, STOCK) == 0 and lg(LG_UNK) == unk0 and K.pg.count(1) == EARLY_USED)
# 3. the wall on the 128 MB console
r = boot('mem64=1\r\nm64_fbkb=0\r\n')
s = st()
want_chunks = -(-(PAGES - BUDGET - DEV_IMG // 4096) // 16)
check('mem64=1: wall up, state 1, FB pool size 0 (no pool, stock-like)', r == 0 and rd('m64_on') == 1 and s['state'] == 1, 'chunks %d' % rd('m64_held'))
check('wall = ceil((total - budget - dev image pages) / 16) chunks', rd('m64_held') == want_chunks, '%d vs %d' % (rd('m64_held'), want_chunks))
check('wall takes the upper 64 MB first (every free page above 64 MB is held)', K.pg[BUDGET:].count(0) < 16 and s['wall_up_kb'] >= (BUDGET - 48) // 16 * 64 - 64,
      'upper free pages %d, wall up %d KB' % (K.pg[BUDGET:].count(0), s['wall_up_kb']))
gs = game_seen()
check('the game sees the stock budget (within one 64 KB chunk, never more)', BUDGET - 16 < gs <= BUDGET, 'game %d pages, slack %d B' % (gs, struct.unpack('<i', struct.pack('<I', s['slack']))[0]))
check('telemetry: total / budget / boot avail / dev image', s['total_p'] == PAGES and s['budget_p'] == BUDGET and s['dev_img_kb'] == DEV_IMG >> 10 and s['boot_avail_p'] == PAGES - EARLY_USED)
check('import slots MmAllocateContiguousMemory(Ex) / ExAllocatePool / NtAllocateVirtualMemory -> counting wrappers',
      E.r32(0x1D6728) == S['OCC_m64_w_cex'] and E.r32(0x1D66D4) == S['OCC_m64_w_contig'] and E.r32(0x1D66A0) == S['OCC_m64_w_pool'] and E.r32(0x1D6688) == S['OCC_m64_w_vm'])
# 4. a dev allocation (the profiler's 453 KB histogram) comes out of the wall, not the budget
h0, g0 = rd('m64_held'), game_seen()
wr('m64_dev', 1); va = cfn('fr_pool_alloc', 453 * 1024); wr('m64_dev', 0)
check('dev pool allocation (453 KB): the wall shrinks, the game budget does not', va and rd('m64_held') < h0 and abs(game_seen() - g0) < 16 and game_seen() <= BUDGET,
      'held %d -> %d, game %d -> %d' % (h0, rd('m64_held'), g0, game_seen()))
check('dev KB accounted (pool bytes rounded to pages)', st()['dev_kb'] == 456 + (DEV_IMG >> 10), str(st()['dev_kb']))
d0 = dv_live()
check('dv_mem = the ledger dev-class live bytes: 453 KB pool rounded to pages = 456 KB, nothing else dev yet', d0 == (456 << 10, 456 << 10), '%s' % (d0,))
cfn('fr_pool_free', va)
check('dev free: the wall takes the pages back', rd('m64_held') == h0 and abs(game_seen() - g0) < 16 and st()['dev_kb'] == DEV_IMG >> 10)
check('dv_mem back to 0 with the ledger (the free credits what the allocation booked)', dv_live() == (0, 0), '%s' % (dv_live(),))
# the dv_* entries (src/dev/dv_mem.c): tagged dev, booked in dv_mem and in the ledger alike
vp = cfn('dv_pool_alloc', 100); vc = cfn('dv_contig_alloc', 0x48000, 0, 0x07FFAFFF, 0x4000, 4)
check('dv_pool_alloc 100 B (16-byte rounding) + dv_contig_alloc 0x48000: dev class in the ledger, the same bytes in dv_mem', vp and vc and dv_live() == (112 + 0x48000, 112 + 0x48000), '%s' % (dv_live(),))
cfn('dv_contig_free', vc, 0x48000); cfn('fr_pool_free', vp)
check('dv_contig_free (size ignored under the table) and the pool free: both back to 0', dv_live() == (0, 0), '%s' % (dv_live(),))
# dev scope (task 103 ledger) classifies too
E.call(S['OCC_dev_begin'], args=(0x80F01000,))
va = cfn('fr_contig_alloc', 0x48000, 0, 0x07FFAFFF, 0x4000, 4)
E.call(S['OCC_dev_end'], args=(0x80F01000,))
check('allocation inside a task-103 dev scope is dev memory (dev_depth)', va and rd('m64_held') < h0 and abs(game_seen() - g0) < 16 and rd('dev_depth') == 0)
check('dv_mem = the ledger dev class for a dev-scope contiguous block too (0x48000)', dv_live() == (0x48000, 0x48000), '%s' % (dv_live(),))
cfn('fr_contig_free', va)
# 5. workload allocation (a culler pool, 1 MB) comes out of the budget
f0 = K.free_pages(); va = cfn('fr_pool_alloc', 1 << 20)
check('workload allocation: out of the budget (free -256 pages), wall unchanged, mod_kb 1024',
      va and K.free_pages() == f0 - 256 and rd('m64_held') == h0 and st()['mod_kb'] == 1024)
cfn('fr_pool_free', va)
check('workload free: mod_kb 0, peak kept', st()['mod_kb'] == 0 and st()['mod_peak_kb'] == 1024)
# 6. pressure: refusals and failure counters (cave caller vs stock caller)
K.fail_over = 0x100000
va = cfn('fr_pool_alloc', 2 << 20)
s = st()
check('a refused workload allocation: fail_mod 1, fail_pool 1, caller in the cave (not stock)', va == 0 and s['fail_mod'] == 1 and s['fail_pool'] == 1 and s['fail_stock'] == 0 and s['last_fail_sz'] == 2 << 20)
# stock caller: push 5 args, call [0x1D6728], ret (at 0x1000, below the cave)
code = bytes([0x6A, 0x04, 0x6A, 0x00, 0x68]) + struct.pack('<I', 0x07FFAFFF) + bytes([0x6A, 0x00, 0x68]) + struct.pack('<I', 0x1600000) + bytes([0xFF, 0x15]) + struct.pack('<I', 0x1D6728) + bytes([0xC3])
E.mu.mem_write(0x1000, code); E.call(0x1000)
s = st()
check('a refused stock XPhysicalAlloc-style call is counted as stock (Halo / XDK out of memory)', E.mu.reg_read(UC_X86_REG_EAX) == 0 and s['fail_contig'] == 1 and s['fail_stock'] == 1 and s['last_fail_ra'] < 0x3B5000,
      'ra 0x%x' % s['last_fail_ra'])
for t, cnt in ((0x2000, 0), (0x1000, 1)):      # MEM_RESERVE failure is address space: not counted; MEM_COMMIT is
    cfn('m64_w_vm', 0x80F02000, 0, 0x80F02004, t, 4)
    check('NtAllocateVirtualMemory: %s failure %s' % ('commit' if cnt else 'reserve', 'counted' if cnt else 'not counted'), st()['fail_vm'] == cnt)
K.fail_over = None
# 7. the largest free block probe + min free tracking
cfn('m64_sample', 1)
s = st(); big = K.largest() * 4
check('largest-free-block probe = the model largest run (64 KB resolution), probe allocations all freed',
      big - 64 <= s['free_max_kb'] <= big and s['probe_n'] >= 1 and K.pg.count(1) == EARLY_USED + held_pages(), '%d vs %d KB' % (s['free_max_kb'], big))
check('avail sample (pages) and the minimum seen', s['avail_p'] == K.free_pages() and s['avail_min_kb'] <= K.free_pages() * 4)
# 8. SEAM's RAM-size decision sees the budget: the stock 2 MB arena
wr('se_abud', 0); wr('seam_arkb', 0)
b = cfn('se_budget')
check('se_budget under mem64: the stock 64 MB decision (2 MB arena)', b == 2 << 20, hex(b))
# 9. the KBC crash page at 0x06000000 (inside the wall): the chunk is handed back, the page is dev memory
h1 = rd('m64_held'); cfn('m64_kbc', 0x06000000); kva = cfn('dv_page_alloc', 0x06000000); cfn('m64_kbc_done', 1 if kva else 0)
check('KBC page: its wall chunk handed back, the fixed page reserved, 4 KB dev, budget unchanged',
      kva == 0x86000000 and st()['dev_kb'] == (DEV_IMG >> 10) + 4 and abs(game_seen() - g0) < 16 and game_seen() <= BUDGET, 'held %d -> %d' % (h1, rd('m64_held')))
d1 = dv_live()
check('dv_page_alloc booked the KBC page in dv_mem (4 KB), which the ledger never sees (the kernel export, not the slot)', d1 == (0x1000, 0), '%s' % (d1,))
check('dv_mem + dv_img = the mem64 dev total (dev_kb): both ledgers hold the same dev memory', (dv_live()[0] + 0xFFF >> 12) * 4 + (DEV_IMG >> 10) == st()['dev_kb'], '%d KB vs %d KB' % ((dv_live()[0] + 0xFFF >> 12) * 4 + (DEV_IMG >> 10), st()['dev_kb']))
# 9b. #467 the stats MEM lines (pf_ov.c): top MEM = ALL - DEV (what a release build would show), the DEV page's `MEM ALL .. DEV ..`
E.mu.mem_write(S['OCC_st_mmstats'] if 'OCC_st_mmstats' in S else S['st_mmstats'], struct.pack('<3I', 36, K.total, K.free_pages()))
E.w32(S['OCC_dv_img'], DEV_IMG)                    # (10_core_hooks stores it at boot; this harness boots m64_boot directly)
E.mu.mem_write(S['OCC_pf_ov_lv'], b'\x03'); E.call(S['stats_build'])
pg_ = [l for l in E.mem(S['st_text'], 8192).decode('utf-16-le').split('\0')[:40]]
top_ = re.search(r'MEM (\d+)\.(\d)/(\d+)MB', ' '.join(pg_)); all_ = re.search(r'MEM ALL (\d+)\.(\d) DEV (\d+)\.(\d)MB', ' '.join(pg_))
dev_pg = (dv_live()[0] + DEV_IMG + 0xFFF) >> 12; all_pg = K.total - K.free_pages() - rd('m64_held') * 16
tenths = lambda pg: pg * 10 >> 8
check('stats DEV page: `MEM ALL a DEV d` = used incl. the wall-excluded pages, dev = dv_mem + dv_img in pages', bool(all_) and int(all_[1]) * 10 + int(all_[2]) == tenths(all_pg) and int(all_[3]) * 10 + int(all_[4]) == tenths(dev_pg), '%s' % (all_ and all_[0],))
check('stats top MEM = ALL - DEV, over the 64 MB budget (a release build would show the same)', bool(top_ and all_) and int(top_[1]) * 10 + int(top_[2]) == tenths(all_pg - dev_pg) and int(top_[3]) == BUDGET >> 8
      and abs(int(top_[1]) * 10 + int(top_[2]) - tenths(BUDGET - K.free_pages())) <= 1, '%s' % (top_ and top_[0],))
E.mu.mem_write(S['OCC_pf_ov_lv'], b'\x00')
E.w32(S['OCC_occ_rec'], 0x80F00000); E.mu.mem_write(S['OCC_pf_ov_lv'], b'\x03'); E.call(S['stats_build']); E.w32(S['OCC_occ_rec'], 0); E.mu.mem_write(S['OCC_pf_ov_lv'], b'\x00')   # the culler test recorder pool (asm-allocated, DEV level only) counts as dev: +96 pages in the DEV term
rp_ = re.search(r'MEM ALL (\d+)\.(\d) DEV (\d+)\.(\d)MB', ' '.join(E.mem(S['st_text'], 8192).decode('utf-16-le').split('\0')[:40]))
check('stats DEV term includes the culler test recorder pool (384 KB = 96 pages) while occ_rec is set', bool(rp_) and int(rp_[3]) * 10 + int(rp_[4]) == tenths(dev_pg + 96), '%s' % (rp_ and rp_[0],))
# 10. m64_frame catches up a skipped (busy) balance
wr('m64_busy', 1); wr('m64_dev', 1); va = cfn('fr_pool_alloc', 256 << 10); wr('m64_dev', 0); wr('m64_busy', 0)
skipped = st()['busy_skip']
cfn('m64_frame')
check('a balance skipped while busy (DPC re-entry) is caught up by the next m64_frame', skipped >= 1 and rd('m64_held') == -(-(PAGES - BUDGET - DEV_IMG // 4096 - 1 - 64) // 16), str(rd('m64_held')))
cfn('fr_pool_free', va)
# 11. the ini save keeps the request
buf = 0x80F03000; n = cfn('m64_ini_put', buf); txt = E.mem(buf, n).decode()
check('ini save writes mem64 / m64_kb / m64_fbkb / m64_probe while requested', txt == 'mem64=1\r\nm64_kb=65536\r\nm64_fbkb=0\r\nm64_probe=600\r\n', repr(txt))
wr('m64_req', 0)
check('cleared request: nothing written (the next boot is a normal 128 MB boot)', cfn('m64_ini_put', buf) == 0)
# 12. fb_pool_init: no pool under mem64 with m64_fbkb 0; the normal 42.5 MiB pool otherwise
E.w32(S['g_fbpool_base'], 0); E.w32(S['g_m64_fb'], 0); E.call(S['fb_pool_init'])
check('fb_pool_init under mem64, m64_fbkb 0: no pool (D3D allocates per mode from the kernel, as stock)', E.r32(S['g_fbpool_base']) == 0)
E.w32(S['g_m64_fb'], 8 << 20); E.call(S['fb_pool_init'])
check('fb_pool_init under mem64, m64_fbkb 8192: an 8 MB pool', E.r32(S['g_fbpool_end']) - E.r32(S['g_fbpool_base']) == 8 << 20)
E.w32(S['g_fbpool_base'], 0); E.w32(S['g_m64_fb'], 0xFFFFFFFF); K.fail_over = 0x2A80000 - 1; fl = st()['fail_contig']
E.call(S['fb_pool_init'])
check('fb_pool_init with mem64 off: asks for FB_POOL_HUGE (42.5 MiB)', st()['fail_contig'] == fl + 1 and st()['last_fail_sz'] == 0x2A80000)
K.fail_over = None
# 13. #670: the dw arena (4 MB at 76 MB, dw_boot right after the memory-limit patch) is reserved BEFORE the wall: the wall must come up around it and count it as dev memory once
if 'OCC_dw_boot' in S:
    K = Kernel(PAGES); K.use(0, 2000); wr('m64_held', 0); wr('m64_dev_bytes', 0); wr('dv_mem', 0); wr('m64_on', 0)
    E.mu.mem_map(0x84C00000, 0x400000); E.kx(156, 'KeTickCount', 0)                  # (the arena's kernel VA range, and the tick count variable dw_boot reads)
    E.mu.mem_write(INI, b'dw=1\r\nhang_s=10\r\n\0'); cfn('dw_boot', INI)
    check('dw arena reserved at 76 MB (fresh), 4 MB in dv_mem', rd('dw_base') == 0x84C00000 and dv_live()[0] == 0x400000, '%x %d' % (rd('dw_base'), dv_live()[0]))
    check('the boot meter ran in its tail range only: 0x44000..0x3D0000 (EP-after, hash, page-table copy, stash) and the meter range after it are all zero',
          not any(E.mem(0x84C00000 + 0x44000, 0x3D0000 - 0x44000)) and not any(E.mem(0x84C00000 + 0x3D0000, 0x1000)) and not any(E.mem(0x84C00000 + 0x3F0000, 0xA000)))
    for o in (0x44000, 0x64000, 0xAF000, 0x3D0010, 0x3F0020): E.w32(0x84C00000 + o, 0xA5A5A5A5)       # a KEPT boot (second dw_boot on the intact arena) must not touch what S4 will keep there
    kva = rd('dw_base'); K.free(kva); wr('dv_mem', 0); cfn('dw_boot', INI)    # (the reset: the kernel hands the block out again, the bytes are still there)
    check('kept arena: dw_boot keeps the control block (state 2) and the meter does not run', E.r32(S['OCC_dw_st']) == 2 and rd('dw_base') == kva)
    check('kept arena: sentinels in the S4 ranges (hash, page-table copy, stash) survive the boot', all(E.r32(0x84C00000 + o) == 0xA5A5A5A5 for o in (0x44000, 0x64000, 0xAF000, 0x3D0010, 0x3F0020)))
    for o in (0x44000, 0x64000, 0xAF000, 0x3D0010, 0x3F0020): E.w32(0x84C00000 + o, 0)
    r = boot('mem64=1\r\nm64_fbkb=0\r\n')
    dvkb = (dv_live()[0] + 0xFFF >> 12) * 4 + (DEV_IMG >> 10)
    check('with the arena carved out the wall still comes up (state 1, chunks held)', rd('m64_on') == 1 and st()['state'] == 1 and rd('m64_held') > 0, 'held %d chunks' % rd('m64_held'))
    check('dv_mem + dv_img == M64_DEV_KB with the arena present (the arena counted once)', dvkb == st()['dev_kb'], '%d KB vs %d KB' % (dvkb, st()['dev_kb']))
    check('the game still sees no more than the stock budget with the arena present', game_seen() <= BUDGET, '%d pages' % game_seen())
print('FAILED' if fails else 'ALL OK')
sys.exit(bool(fails))
