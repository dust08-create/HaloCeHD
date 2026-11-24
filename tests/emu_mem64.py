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
def mmq(a):
    E.mu.mem_write(a[0] + 4, struct.pack('<2I', K.total, K.free_pages())); return 0
E.kx(181, 'MmQueryStatistics', 1, mmq)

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
r = boot('hang_s=10\r\n')
check('no mem64 key: m64_boot returns -1 (normal FB pool), no wall, slots untouched',
      r == 0xFFFFFFFF and rd('m64_on') == 0 and rd('m64_held') == 0 and K.pg.count(1) == EARLY_USED and E.r32(0x1D6728) == EMU_STUB + 0xD400)
# 2. a stock-RAM console: nothing to wall
K64 = K; K = Kernel(BUDGET); K.use(0, 2000)
r = boot('mem64=1\r\n')
check('mem64=1 on a 64 MB console: state 2 (already stock), no wall, -1', r == 0xFFFFFFFF and rd('m64_on') == 0 and st()['state'] == 2 and rd('m64_held') == 0)
K = K64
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
cfn('fr_pool_free', va)
check('dev free: the wall takes the pages back', rd('m64_held') == h0 and abs(game_seen() - g0) < 16 and st()['dev_kb'] == DEV_IMG >> 10)
# dev scope (task 103 ledger) classifies too
E.call(S['OCC_dev_begin'], args=(0x80F01000,))
va = cfn('fr_contig_alloc', 0x48000, 0, 0x07FFAFFF, 0x4000, 4)
E.call(S['OCC_dev_end'], args=(0x80F01000,))
check('allocation inside a task-103 dev scope is dev memory (dev_depth)', va and rd('m64_held') < h0 and abs(game_seen() - g0) < 16 and rd('dev_depth') == 0)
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
h1 = rd('m64_held'); cfn('m64_kbc', 0x06000000); kva = K.contig(0x1000, 0x06000000, 0x06000FFF); cfn('m64_kbc_done', 1 if kva else 0)
check('KBC page: its wall chunk handed back, the fixed page reserved, 4 KB dev, budget unchanged',
      kva == 0x86000000 and st()['dev_kb'] == (DEV_IMG >> 10) + 4 and abs(game_seen() - g0) < 16 and game_seen() <= BUDGET, 'held %d -> %d' % (h1, rd('m64_held')))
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
print('FAILED' if fails else 'ALL OK')
sys.exit(bool(fails))
