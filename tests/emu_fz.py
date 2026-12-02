#!/usr/bin/env python3
"""#250 (D-arch-63 / 64 / 65, #249): the Z: cache budget of src/fsx.c, run through the build's real functions on the simulated FATX volume
(tests/fatx_sim.py) with Halo's five slots in place: ONE budget (FZ_BUDGET, 47 MiB) for the .sm edge cache and the .smm model cache, a 4 MiB
free-space floor, LRU eviction, the loaded map's file pinned. These nine checks were the "249" block of tests/emu_gpu.py's SEAM section (a 6 minute
run behind the whole SEAM world); here they run alone in seconds and the gate runs them (gate/emu_suites.toml, keep.fz) whenever src/fsx.c or
src/seam*.c change. The .smm writer's file-full rule (seam_model_cache.c, emu_gpu.py seam063 "067 file full") needs the SEAM world and stays in
emu_gpu.py (EMU_GPU_ONLY=seam EMU_SEAM_ONLY=063, about 25 s).

Calling convention (read this before calling another static function of the build): fz_admit, fz_mok, fz_mbegin and fz_note are `static` and
compiled regparm(3) (GCC's convention for a local function whose address is not taken): the first three integer / pointer arguments go in EAX,
EDX, ECX (in that order), NOT on the stack; the result is EAX. Calling one with its arguments pushed (the cdecl habit) reads garbage registers and
fails in ways that look like a logic bug. Static symbols are not in the .map: their addresses come from the build's .nm file (NM below; '.constprop' /
'.isra' suffixes dropped). A non-static function (fz_* exported, an OCC_ symbol) takes its arguments on the stack. Check the disassembly when in doubt
(an address-taken static or a clone can differ): `objdump -d` of the build or tools/re/re.py.
usage: emu_fz.py build.xbe build.map"""
import sys, struct, os, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools')); sys.path.insert(0, os.path.dirname(__file__))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
import fatx_sim
from fatx_sim import Fatx
XBE, MAP = sys.argv[1], sys.argv[2]
fails = []
nchecks = [0]
def check(name, ok, info=''):
    nchecks[0] += 1
    print('  %-96s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
E = Emu(XBE, MAP); S = E.S
for _l in open(os.path.splitext(MAP)[0] + '.syms'):               # the C module's globals (OCC_<name> equates)
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: S[_m.group(1)] = int(_m.group(2), 16)
NM = {}                                                            # every function by name, static ones too, from the .nm file
for _l in open(os.path.splitext(MAP)[0] + '.nm'):
    _q = _l.split()
    if len(_q) == 3 and _q[1] in 'tT': NM.setdefault(_q[2].split('.')[0], int(_q[0], 16))
_missing = [n for n in ('fz_pin', 'fz_admit', 'fz_mok', 'fz_mbegin', 'fz_note') if n not in NM]
if _missing:                                                       # (a refactor that inlines or drops one: the suite must say so, not die in a KeyError)
    check('the build has the static functions / data the checks call (.nm: noinline noclone in fsx.c)', False, _missing)
    print('FAILED: %s' % fails); sys.exit(1)
SMS = lambda n: S['OCC_' + n]
r = E.r32
mem = E.mem
FSX = Fatx(E)

ZD, MIB, BUDGET = '\\??\\Z:\\h720\\seam\\', 1 << 20, 0x2F00000
STR = 0x50A000                                                     # (the argument strings: the emulator's stack page, below the call frame at 0x50F000)
def zcall(fn, *args):
    """call the build's static function `fn` (regparm(3): EAX, EDX, ECX = the first three arguments; a str is copied to emulator memory and passed by pointer); returns EAX"""
    regs = []
    for i, a in enumerate(args):
        if isinstance(a, str): E.mu.mem_write(STR + 64 * i, a.encode() + b'\0'); regs.append(STR + 64 * i)
        else: regs.append(a)
    regs += [0] * (3 - len(regs))
    E.call(NM[fn], eax=regs[0], edx=regs[1], ecx=regs[2])
    return E.mu.reg_read(UC_X86_REG_EAX)
def zslots(missing=None, sizes=None, stock6=False):                # Halo's pre-allocated slots on Z: with the slot patch (#244): cache000..004 + savegame.bin
    for n_, sz_ in fatx_sim.HALO_Z_SLOTS + (fatx_sim.HALO_Z_STOCK_EXTRA,):
        FSX.files.pop('\\??\\z:\\' + n_, None)
        if n_ != missing and (stock6 or n_ != fatx_sim.HALO_Z_STOCK_EXTRA[0]): FSX.put('\\??\\Z:\\' + n_, (sizes or {}).get(n_, sz_))
def zfresh(files=(), zfree=None):
    zslots(); FSX.zcap = 1 << 40
    for k_ in [k_ for k_ in FSX.files if k_.startswith('\\??\\z:\\h720\\seam\\')]: FSX.files.pop(k_)
    for n_ in ('se_migrated', 'fz_state', 'fz_n', 'fz_total'):
        if 'OCC_' + n_ in S: E.w32(SMS(n_), 0)
    E.mu.mem_write(NM['fz_pin'], bytes(44))
    FSX.mkdir('\\??\\Z:\\h720'); FSX.mkdir('\\??\\Z:\\h720\\seam')
    for n_, sz_ in files: FSX.put(ZD + n_, sz_)          # (oldest first: the table starts in the order of the last write times)
    if zfree is not None: FSX.set_zfree(zfree)
zlive = lambda: sorted(k_[len(ZD):] for k_ in FSX.files if k_.startswith(ZD.lower()))
halo4 = lambda: sorted(k_ for k_ in FSX.files if k_.startswith('\\??\\z:\\') and k_.count('\\') == 3)

print('== #249 / #250: the Z: budget of fsx.c (fz_mbegin / fz_admit / fz_mok / fz_note, the real functions of the build, on the simulated FATX volume)')
# (1) the budget: the table holds .sm and .smm files together; the oldest others leave until the new file fits
zfresh([('old1.smm', 20 * MIB), ('old2.smm', 20 * MIB), ('edge.sm', 3 * MIB), ('x.s~', 100)])
ev_ = r(SMS('fz_evict')); ok_ = zcall('fz_mbegin', 'cur.smm', 12 * MIB, 12 * MIB)
check('249 budget: .smm + .sm share one table (scan: 3 files, the .s~ leftover deleted); 43 MiB + a 12 MiB map file > 47 MiB: the OLDEST other (old1.smm) leaves, nothing else',
      ok_ == 1 and zlive() == ['edge.sm', 'old2.smm'] and r(SMS('fz_evict')) == ev_ + 1 and r(SMS('fz_n')) == 3 and r(SMS('fz_total')) == (20 + 3 + 12) * MIB, (ok_, zlive(), r(SMS('fz_n')), r(SMS('fz_total')) // MIB))
check('249 the Z: folders exist, the file is the PINNED one and Halo\'s slots are untouched (nothing but the mod\'s files changed)',
      '\\??\\z:\\h720\\seam' in FSX.dirs and mem(NM['fz_pin'], 8) == b'cur.smm\0' and len(halo4()) == 6, (mem(NM['fz_pin'], 8), halo4()))
# (2) the pinned map is never evicted, even by a SEAM edge cache write that needs the room (D-arch-63)
FSX.put(ZD + 'cur.smm', 12 * MIB)                       # (what the module's writer would have created)
ev_ = r(SMS('fz_evict'))
a_ = zcall('fz_admit', 'x.sm', 30 * MIB, 30 * MIB)
b_ = zcall('fz_admit', 'y.sm', 40 * MIB, 40 * MIB)
check('249 pin: a 30 MiB file takes old2.smm (LRU); a 40 MiB one would need the pinned cur.smm too: refused (1 = over the budget), edge.sm gone, cur.smm kept',
      a_ == 0 and b_ == 1 and zlive() == ['cur.smm'] and r(SMS('fz_evict')) == ev_ + 2 and r(SMS('fz_total')) == 12 * MIB, (a_, b_, zlive(), r(SMS('fz_total')) // MIB))
# (3) a read counts as use: the file touched last survives, the older one goes
zfresh([('a.smm', 10 * MIB), ('b.smm', 10 * MIB)])
zcall('fz_mok', 'a.smm'); zcall('fz_mok', 'other.smm')            # (a is used after b; the pin moves on to other.smm)
c_ = zcall('fz_admit', 'x.sm', 35 * MIB, 35 * MIB)
check('249 LRU: a.smm was opened (used) after b.smm: b.smm is the one that leaves', c_ == 0 and zlive() == ['a.smm'], (c_, zlive()))
# (4) no 6 MiB cap on a model file: a map file as big as the whole budget is taken, every other file leaves; one byte more is refused
zfresh([('o1.sm', 4 * MIB), ('o2.smm', 8 * MIB)])
big_ = zcall('fz_mbegin', 'huge.smm', BUDGET, BUDGET); fz_ = r(SMS('fz_total'))
over_ = zcall('fz_mbegin', 'huge.smm', BUDGET + 1, 4096)
check('249 no 6 MiB cap (D-arch-63): a model file of the whole budget (47 MiB) is accepted, the others go; BUDGET + 1 byte is refused',
      big_ == 1 and fz_ == BUDGET and zlive() == [] and over_ == 0, (big_, fz_ // MIB, zlive(), over_))
# (5) the floor: free space must cover the growth + 4 MiB; the mod's own oldest files go back first, the pinned file never
zfresh([('o1.smm', 6 * MIB), ('o2.smm', 6 * MIB), ('o3.sm', 1 * MIB)], zfree=2 * MIB)
fl_ = zcall('fz_mbegin', 'cur.smm', 8 * MIB, 8 * MIB)
check('249 floor: 2 MiB free, a write of 8 MiB needs 8 + 4 MiB: o1 and o2 (6 MiB each) go back oldest first, o3.sm stays (14 MiB free)',
      fl_ == 1 and zlive() == ['o3.sm'] and r(SMS('fz_state')) & 2 == 0, (fl_, zlive(), r(SMS('fz_state'))))
zfresh([('cur.smm', 5 * MIB), ('o1.sm', 1 * MIB)], zfree=1 * MIB)
zcall('fz_mok', 'cur.smm')
fl_ = zcall('fz_mbegin', 'cur.smm', 20 * MIB, 15 * MIB); mk_ = len(FSX.log)
again_ = zcall('fz_mbegin', 'cur.smm', 20 * MIB, 15 * MIB)
check('249 floor: the volume cannot give 15 + 4 MiB even with every other file gone: refused, FZ_FULL set, the pinned file stays, the next try is quiet (no file call)',
      fl_ == 0 and r(SMS('fz_state')) & 2 and zlive() == ['cur.smm'] and again_ == 0 and len(FSX.log) == mk_, (fl_, r(SMS('fz_state')), zlive(), again_, len(FSX.log) - mk_))
# (6) the table follows the committed size (fz_note): a failed commit gives the reservation back, a new file takes an entry
zfresh([('m.smm', 4 * MIB)]); zcall('fz_mok', 'm.smm'); t0_ = r(SMS('fz_total'))
zcall('fz_note', 'm.smm', 9 * MIB); t1_ = r(SMS('fz_total')); zcall('fz_note', 'new.smm', 2 * MIB); t2_ = r(SMS('fz_total')); n2_ = r(SMS('fz_n'))
zcall('fz_note', 'new.smm', 0); t3_ = r(SMS('fz_total'))
check('249 fz_note: size follows the file (4 -> 9 MiB), a new file is counted, size 0 drops its entry', (t0_, t1_, t2_, n2_, t3_) == (4 * MIB, 9 * MIB, 11 * MIB, 2, 9 * MIB), (t0_, t1_, t2_, n2_, t3_))
# (7) D: in a release build: nothing; the dev builds clean D:\aa once (O7)
zfresh([]); FSX.mkdir('\\??\\D:\\aa'); FSX.put('\\??\\D:\\aa\\old.smm', b'x' * 100); FSX.put('\\??\\D:\\aa\\old.sm', b'x' * 100); FSX.put('\\??\\D:\\aa\\keep.txt', b'x')
mk_ = len(FSX.log); zcall('fz_mok', 'q.smm'); aa_ = [x for x in FSX.log[mk_:] if '\\??\\d:\\aa' in str(x[1]).lower()]
if 'OCC_fz_aa_del' in S:
    check('249 dev / playtest build: the one-time cleanup removes the old D:\\aa *.sm / *.smm (not foreign files)', r(SMS('fz_aa_del')) >= 2 and '\\??\\d:\\aa\\old.smm' not in FSX.files and '\\??\\d:\\aa\\keep.txt' in FSX.files)
else:
    check('249 release build: no D:\\aa path is touched at all (D-arch-64: D: is for screenshots and the ini only)', not aa_ and '\\??\\d:\\aa\\old.smm' in FSX.files, aa_)
print('\n  %d checks (the 249 block of emu_gpu.py had 9)' % nchecks[0])
if nchecks[0] != 9: fails.append('check count %d, not 9: a check was dropped or added (update this number and the ticket)' % nchecks[0])
print('ALL OK' if not fails else 'FAILED: %s' % fails)
sys.exit(1 if fails else 0)
