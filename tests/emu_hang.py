#!/usr/bin/env python3
"""task 093: boot-attempt guard + heartbeat watchdog (src/dev/hang.c; dev flavours: playtest / ptagent / telem / study; release has none).
Boot guard, through the real asm ini_load (kernel_init) on a simulated FATX D: that survives "power cycles" (a fresh emulator per boot):
fresh boot writes the pending attempt; the healthy mark clears it (60 s, 600 Presents, a map load or a core load); my own pending attempt -> quick
reboot into good.xbe with a fresh record; good.xbe boots normally (the fallback never re-triggers); a known-bad image goes straight to
good.xbe; good.xbe pending (the fallback failed too) -> dashboard by the cold reset (task 096) and the record cleared; no good.xbe ->
the same; task 096: a planned relaunch (PC 'X' / cmd 5, through the real asm sites) before healthy -> the next boot is normal, the crash
relaunch (telem_kexec alone) still falls back, Halo's core_load goes through the counting hook; another
image's pending attempt (test.xbe) or a new tag is a fresh attempt; boot_guard=0 / D: unusable / unwritable -> no guard, no launch.
#150: after healthy only a crash-marked end (hg_crashed, called by the crash catcher before its relaunch) takes a strike, 2 in a row = bad, good.xbe too (-> dashboard); power-off / exit takes none.
Watchdog (#184, D-arch-44: the clock-interrupt ISR hg_isr, entered through a real emulated IDT gate; only the kernel's clock handler and the reset port are modelled): fires only after hang_s seconds without a heartbeat, also for a loop at DISPATCH_LEVEL fed only clock ticks; beat advancing -> never; #160: before the first Present it counts from arm time and fires after hang_s x12 (120 s), holds do not extend it;
hg_hold / fx_busy / core_save / core_load / precache bytes -> the HG_HOLDX longer limit; hang_s=0 -> off; fire = the catcher's record
(telem: 'HANG', the KBC page format, no send from the ISR) then the reset address; the IDT gate taken at boot, the kernel handler put back by hg_stop; the profiler chain (IDT -> prof_isr -> hg_isr -> kernel).
usage: emu_hang.py build.xbe build.map"""
import sys, struct, os, re, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools')); sys.path.insert(0, os.path.dirname(__file__))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
from fatx_sim import Fatx
from crashlog import render_report
XBE, MAP = sys.argv[1], sys.argv[2]
fails = []
def check(name, ok, info=''):
    print('  %-96s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
_syms = {}
for _l in open(os.path.splitext(MAP)[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m: _syms[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_hg_boot' not in _syms:
    print('nothing to test: no task 093 guard in this build (release)'); print('ALL OK'); sys.exit(0)
FLG = '\\??\\d:\\h720boot.flg'; GOOD = '\\??\\d:\\good.xbe'
DIR = b'\\Device\\Harddisk0\\Partition1\\Apps\\Halo720'
RESET = EMU_STUB + 0xF900
IDT = 0x6E0000; HGV = 0x30; KERN = 0x80012340; CSTK = 0x6D0F00                     # emulated IDT / clock vector / the kernel's handler / the interrupted stack (low memory the harness maps)

class Boot:
    """one power-on: a fresh emulator; disk = {lower path: bytes} carried from the previous boot"""
    def __init__(s, disk, leaf=b'dev.xbe', tag=None, ini=b'', ro=False, gate=None, gtype=0x8E00, nowrite=False, hangio=False, hangini=False):
        s.irql = 2                                                                    # KeGetCurrentIrql: DISPATCH (the clock ISR sits on the interrupted IRQL); the crash catcher's test sets 0
        s.E = E = Emu(XBE, MAP); s.S = S = E.S; S.update(_syms)
        # #184: the watchdog is the clock-interrupt ISR: a real IDT in emulated memory, vector 0x30 = the kernel's handler (the one modelled kernel part:
        # it is 'the original ISR', a halt the run stops on). hg_arm reads it with the real `sidt` and takes the gate over; ticks enter through the gate.
        try: E.mu.mem_map(0x600000, 0x100000)
        except UcError: pass
        E.mu.mem_write(IDT, bytes(0x800)); E.mu.reg_write(UC_X86_REG_IDTR, (0, IDT, 0x7FF, 0))
        s.gate0 = KERN if gate is None else gate
        E.mu.mem_write(IDT + HGV * 8, struct.pack('<HHHH', s.gate0 & 0xFFFF, 8, gtype, s.gate0 >> 16)); E.mu.mem_write(KERN, b'\xF4')
        E.call(S['apply_static_patches'])
        s.fs = fs = Fatx(E); fs.hook_asm(S)
        s.hung = False
        if hangio or hangini:                                                         # #183 / #192: the flag file's (hangio) or the ini's (hangini: fx_ini_load, the first D: read of a boot) open never returns (the emulator stops there, like a stalled device)
            _nm, _n, _fn = E.stubs[fs.addr['NtCreateFile']]
            _what = 'halo_hd.ini' if hangini else 'h720boot.flg'
            def _hang(a):
                if _what in fs._path(a[2]).lower(): s.hung = True; E.mu.emu_stop(); return 0
                return _fn(a)
            E.stubs[fs.addr['NtCreateFile']] = (_nm, _n, _hang)
        for k, v in disk.items(): fs.put(k, v)
        if ini: fs.put('\\??\\D:\\halo_hd.ini', ini)
        if ro: fs.ro.add('d')
        if nowrite: fs.fail_after[FLG] = 0                                            # every write to the flag fails (device error / full)
        E.mu.mem_map(0xFD000000, 0x1000000)                                         # NV2A MMIO (the catcher's report reads PGRAPH registers)
        s.calls = []; s.launched = None; s.tick = [1000]
        def kx(o, name, n, fn):
            a = 0x80040000 + o * 16; E.w32(0x80012000 + 4 * (o - 1), a - 0x80010000); E.stubs[a] = (name, n, fn)
        def var(o, va): E.w32(0x80012000 + 4 * (o - 1), va - 0x80010000)
        img = DIR + b'\\' + leaf
        E.mu.mem_write(0x80041000, img + b'\0'); E.mu.mem_write(0x80040F00, struct.pack('<HHI', len(img), len(img) + 1, 0x80041000)); var(326, 0x80040F00)
        var(164, 0x80040F10); E.w32(0x80040F10, 0)                                    # LaunchDataPage (kernel variable)
        var(156, 0x80040F20); E.w32(0x80040F20, 1000)                                 # KeTickCount
        s.pages = [0x80E00000]
        s.gates = []                                                                  # the clock gate's handler at each landmark of a launch (#183 / #184 order)
        def contig(a): p = s.pages[0]; s.pages[0] += 0x1000; s.calls.append('contig'); s.gates.append(('contig', s.gate())); return p
        def hrtf(a):
            ldp = E.r32(0x80040F10); s.calls.append(('HalReturnToFirmware', a[0])); s.gates.append(('hrtf', s.gate()))
            s.launched = E.mem(ldp + 8, 200).split(b'\0')[0] if ldp else b'?'
            s.ldp_hdr = struct.unpack('<II', E.mem(ldp, 8)) if ldp else None
            return 0                                                                  # (the emulator returns: hang.c boots on)
        kx(165, 'MmAllocateContiguousMemory', 1, contig); kx(178, 'MmPersistContiguousMemory', 3, lambda a: s.calls.append('persist'))
        kx(49, 'HalReturnToFirmware', 1, hrtf); kx(174, 'MmIsAddressValid', 1, lambda a: 1 if 0x500000 <= a[0] < 0x510000 else 0); kx(103, 'KeGetCurrentIrql', 0, lambda a: s.irql)
        # (no KeInitializeTimerEx / KeInitializeDpc / KeSetTimerEx / KeCancelTimer stubs any more: the watchdog must not use a timer or a DPC)
        E.stubs[RESET] = ('RESET', 0, lambda a: (s.calls.append('RESET'), E.mu.emu_stop()) and 0)   # reached by a jmp: never returns
        if tag is not None:                                                               # another build tag (BUILD_TAG text inside s_cr_head)
            E.mu.mem_write(S['s_cr_head'] + 19, tag + b')\r\n\0')
        E.w32(S['ptr_MmIsAddressValid'], EMU_STUB + 0xF730); E.stubs[EMU_STUB + 0xF730] = ('MmIsAddressValid', 1, lambda a: 1)
        # ini_load passes smc_reset_polled: point the reset at a stub by patching the push (the real one would out to ports;
        # task 096: hg_boot itself jumps there for the dashboard path)
        lo = S['ini_load']; code = E.mem(lo, 0x200); pat = b'\x68' + struct.pack('<I', S['smc_reset_polled'])
        assert code.count(pat) == 1, 'ini_load: push smc_reset_polled not found'
        E.mu.mem_write(lo + code.index(pat) + 1, struct.pack('<I', RESET))
        E.stubs[0x031A10] = ('core_load', 0, lambda a: (s.calls.append('core_load'), 1)[1])   # Halo's core_load (the hooks call it)
        s.boot()
    def boot(s):
        E, S = s.E, s.S
        # #192: kernel_init's order: hg_early (arm, default limit) first, then ini_load (its D: I/O, then hg_boot). A build without hg_early (the #184 base) goes straight to ini_load.
        if 'OCC_hg_early' in S: E.call(S['OCC_hg_early'], args=(RESET,))
        E.call(S['ini_load'])
        E.w32(S['OCC_hg_reset'], RESET)
    def u32(s, n): return s.E.r32(s.S[n])
    def rec(s):
        d = s.fs.files.get(FLG); d = bytes(d[1]) if d else None
        if not d or len(d) < 88: return None
        m, st = struct.unpack('<II', d[:8]); strikes = struct.unpack('<I', d[88:92])[0] if len(d) >= 92 else 0
        return (m == 0x47423748, st, d[8:48].split(b'\0')[0], d[48:88].split(b'\0')[0], strikes)
    def disk(s): return {v[0]: bytes(v[1]) for k, v in s.fs.files.items()}
    def present(s, n, ms=None, mapgen=None):
        if mapgen is not None: s.E.w32(s.S['OCC_pbc_mapgen'], mapgen)
        if ms is not None: s.E.w32(0x80040F20, ms)
        for _ in range(n): s.E.call(s.S['OCC_hg_tick'])
    def gate(s):
        lo, sel, g, hi = struct.unpack('<HHHH', s.E.mem(IDT + HGV * 8, 8)); return hi << 16 | lo
    def clk(s, n=1, step=1000, eip=0x3C1234, entry=None, df=False):
        """n clock interrupts through the IDT gate (as the CPU: EIP / CS / EFLAGS pushed on the interrupted stack, the handler from the gate), each
        after step ms of KeTickCount; the run ends where the kernel's handler (KERN) would start. `entry`: enter this address instead (a stale ISR)"""
        E = s.E
        for _ in range(n):
            E.w32(0x80040F20, (E.r32(0x80040F20) + step) & 0xFFFFFFFF)
            E.w32(CSTK, eip); E.w32(CSTK + 4, 8); E.w32(CSTK + 8, 0x2); E.mu.reg_write(UC_X86_REG_ESP, CSTK)
            E.mu.reg_write(UC_X86_REG_EFLAGS, 0x402 if df else 0x2)                  # DF as the interrupted code had it (a gate does not clear it)
            E.mu.emu_start(entry or s.gate(), KERN, count=2_000_000)
    def sec(s, n=1, **kw): s.clk(n, 1000, **kw)                                      # one interrupt per second of KeTickCount (the ISR's 1000 ms edge)

print('== #184 (D-arch-44): the watchdog runs from the clock interrupt, not a DPC: a stall at DISPATCH_LEVEL is reset')
def dispatch_loop(b, max_ms=30000, df=False):
    """the game thread stuck in a loop at DISPATCH_LEVEL (IRQL 2: no thread, DPC or timer runs). The only thing that still happens is the 1 kHz clock
    interrupt, entered through the IDT gate, 1 ms of KeTickCount each. Modelled: the kernel's clock handler (the gate's original target) and the reset
    port I/O (RESET); everything else is the real image. Returns the ms from the last Present to the reset (None: never reset)."""
    b.present(1); t0 = b.E.r32(0x80040F20)
    for _ in range(max_ms):
        b.clk(1, 1, df=df)
        if 'RESET' in b.calls: return b.E.r32(0x80040F20) - t0
    return None
b = Boot({}); ms = dispatch_loop(b)
check('#184 a DISPATCH loop fed only clock ticks through the IDT gate resets within [limit, limit + 1] s (hang_s 10): %s ms' % ms, ms is not None and 10000 <= ms <= 11010, ms)
check('#184 ... exactly once, from the clock interrupt: hg_fired 1, one ISR entry per tick (hg_ints), no timer / DPC kernel call needed (none is stubbed)',
      b.u32('OCC_hg_fired') == 1 and b.u32('OCC_hg_ints') == ms, (b.u32('OCC_hg_fired'), b.u32('OCC_hg_ints')))
b = Boot({}, ini=b'hang_s=3\r\n'); ms = dispatch_loop(b)
check('#184 hang_s=3: the same loop resets within [3, 4] s: %s ms' % ms, ms is not None and 3000 <= ms <= 4010, ms)
b = Boot({}, ini=b'hang_s=0\r\n'); ms = dispatch_loop(b, 20000)
check('#184 hang_s=0: the loop is never reset (watchdog off)', ms is None)
b = Boot({}); b.present(1)
for _ in range(20): b.clk(1, 500); b.present(1)
check('#184 a Present every 0.5 s through the same gate: never fires', 'RESET' not in b.calls and b.u32('OCC_hg_fired') == 0)
if 'OCC_telem_hang_rec' in _syms:
    def send_rig(b):                                                                  # the XNet send path of the fatal report, with its two kernel-ish calls stubbed
        E, S = b.E, b.S
        E.w32(S['OCC_telem_fatal_spin'], 1); E.w32(S['OCC_telem_pc_mac_ok'], 1); E.w32(S['OCC_tl_tx'], 0x680000); E.mu.mem_write(0x680000, bytes(16 * 1536))
        E.w32(0x262A78, 0x6C0000); E.mu.mem_write(0x6C0000, bytes(0x400))
        E.stubs[0x1B3FE9] = ('XN_TXQ', 2, lambda a: 0); E.stubs[0x1B40D4] = ('XN_TXDPC', 0, lambda a: 0)
        E.mu.mem_write(0x80F00000, bytes(0x1000)); E.w32(S['OCC_telem_kbc_page'], 0x80F00000); E.w32(S['OCC_telem_kbc_mode'], 1)   # the page + mode bit 0: 'also send'
    b = Boot({}); send_rig(b); b.E.mu.mem_write(0x508000, bytes(0x400)); b.E.call(b.S['OCC_telem_kbc'], args=(0x508000, 1, 0x202))
    check('#184 control: the bugcheck record with the page + mode 1 DOES send (telem_tx_raw rises), so the rig can see a send', b.u32('OCC_telem_tx_raw') > 0, b.u32('OCC_telem_tx_raw'))
    b = Boot({}); send_rig(b); ms = dispatch_loop(b)
    h = struct.unpack('<4I', b.E.mem(0x80F00000, 16)); txt = b.E.mem(0x80F00010, h[1]) if h[1] < 0xF00 else b''
    check('#184 the hang record from the clock ISR: written to the persistent page (HANG, irql 2, the interrupted stack), NO send (an XNet send at IRQL 2 may be what it interrupted)',
          ms is not None and b.u32('OCC_telem_tx_raw') == 0 and h[0] == 0x4B303442 and render_report(txt).startswith(b'HANG WATCHDOG') and b'irql=00000002' in txt, (ms, b.u32('OCC_telem_tx_raw'), hex(h[0])))
    import zlib
    b = Boot({}); send_rig(b); ms = dispatch_loop(b, df=True)
    h = struct.unpack('<4I', b.E.mem(0x80F00000, 16)); txt = b.E.mem(0x80F00010, h[1]) if h[1] < 0xF00 else b''
    check('#184 F1 interrupted with DF=1 (mid `std; rep movs`): the ISR clears it, the hang record is intact (page CRC, HANG text, idle_s 0a) and the reset fires',
          ms is not None and h[0] == 0x4B303442 and zlib.crc32(txt) & 0xFFFFFFFF == h[2] and render_report(txt).startswith(b'HANG WATCHDOG') and b'idle_s=0000000a' in txt, (ms, hex(h[0])))
    b = Boot({}); send_rig(b); b.E.w32(b.S['OCC_telem_kbc_page'], 0); b.E.mu.mem_write(0x508000, bytes(0x400)); b.E.call(b.S['OCC_telem_kbc'], args=(0x508000, 1, 0x202))
    check('#184 F2 control: with NO page the bugcheck record sends (telem_tx_raw rises)', b.u32('OCC_telem_tx_raw') > 0, b.u32('OCC_telem_tx_raw'))
    b = Boot({}); send_rig(b); b.E.w32(b.S['OCC_telem_kbc_page'], 0); ms = dispatch_loop(b)
    check('#184 F2 no page (early boot): the clock ISR sends NOTHING (the record is lost) and the reset still fires; tl_kbc_nosend is cleared again',
          ms is not None and 10000 <= ms <= 11010 and b.u32('OCC_telem_tx_raw') == 0 and b.u32('OCC_telem_kbc_n') == 1 and b.u32('OCC_tl_kbc_nosend') == 0, (ms, b.u32('OCC_telem_tx_raw')))
if 'OCC_prof_isr' in _syms:
    print('== #184: the profiler chain with the watchdog on (IDT -> prof_isr -> hg_isr -> kernel handler)')
    ARENA = 0x600000
    def prof_boot():
        b = Boot({}); E, S = b.E, b.S; allocs = []
        def alloc(a): allocs.append(E.r32(E.mu.reg_read(UC_X86_REG_ESP) + 4)); return ARENA if len(allocs) == 1 else 0
        E.w32(0x1D66A0, EMU_STUB + 0xD020); E.stubs[EMU_STUB + 0xD020] = ('ExAllocatePool', 1, alloc)
        if not HIST: E.w32(S['OCC_prof_sh'], 0)                                      # ring records = the EIP only (no stack scan: it reads the page tables, unmapped here)
        return b
    HIST = 'OCC_prof_hon' in _syms                                                    # FLIGHTREC builds: req 5 (histogram); ptagent: req 1 (ring)
    INST = 5 if HIST else 1; SAMP = 'OCC_prof_hon' if HIST else 'OCC_prof_on'
    def svc(b, req): b.E.w32(b.S['OCC_prof_req'], INST if req == 5 else req); b.E.call(b.S['OCC_telem_net_tick'])
    b = prof_boot(); svc(b, 5); isr, hgi = b.S['OCC_prof_isr'], b.S['OCC_hg_isr']
    check('req 5 with the watchdog on: accepted (prof_err 0), the gate = prof_isr, prof_orig = hg_isr (not the kernel handler), hg_kern still the kernel handler',
          b.gate() == isr and b.u32('OCC_prof_orig') == hgi and b.u32('OCC_prof_installed') == 1 and b.u32('OCC_prof_err') == 0 and b.u32('OCC_hg_kern') == KERN, (hex(b.gate()), b.u32('OCC_prof_err')))
    b.E.w32(b.S[SAMP], 1); t0, h0 = b.u32('OCC_prof_ticks'), b.u32('OCC_hg_ints'); n0 = b.u32('OCC_prof_hn') if HIST else b.u32('OCC_prof_idx'); b.clk(5, 1)
    n1 = (b.u32('OCC_prof_hn') if HIST else b.u32('OCC_prof_idx')) - n0
    check('every tick runs both: the sample taken, the ISR counted (hg_ints), the original kernel handler reached (the run stops there)',
          b.u32('OCC_prof_ticks') == t0 + 5 and b.u32('OCC_hg_ints') == h0 + 5 and n1 == 5, (b.u32('OCC_prof_ticks') - t0, b.u32('OCC_hg_ints') - h0, n1))
    ms = dispatch_loop(b)
    check('#184 the DISPATCH loop with the profiler sampling: still reset within [limit, limit + 1] s (%s ms), a sample per tick' % ms,
          ms is not None and 10000 <= ms <= 11010 and b.u32('OCC_prof_ticks') == b.u32('OCC_hg_ints'), (ms, b.u32('OCC_prof_ticks'), b.u32('OCC_hg_ints')))
    b = prof_boot(); svc(b, 5); svc(b, 2)
    check('req 2: the gate back to hg_isr (the profiler uninstalls to what it found), the watchdog keeps running', b.gate() == hgi and b.u32('OCC_prof_installed') == 0 and b.u32('OCC_hg_armed') == 1)
    ms = dispatch_loop(b)
    check('... and still resets a DISPATCH loop', ms is not None and 10000 <= ms <= 11010, ms)
    b = prof_boot(); svc(b, 5)
    try: b.E.call(b.S['telem_kexec'])                                                  # (never returns on HW: the emulator stops at the instruction limit / a fault)
    except Exception: pass
    check('telem_kexec with both on: prof_isr out first, then hg_stop: the kernel handler is back in the gate, nothing of this image left', b.gate() == KERN and b.u32('OCC_prof_installed') == 0 and b.u32('OCC_hg_armed') == 0, hex(b.gate()))

TAG = None
print('== boot guard: fresh boot, healthy mark')
b = Boot({})
r = b.rec(); me = r[2] if r else b''
TAG = me.split(b'|')[1] if b'|' in me else b''
check('fresh boot: D:\\h720boot.flg = pending (state 1), cur = "dev.xbe|<BUILD_TAG>", no bad, no launch', r and r[0] and r[1] == 1 and me.startswith(b'dev.xbe|') and TAG and not r[3] and b.launched is None and b.u32('OCC_bg_on') == 1, r)
check('#184 watchdog armed at boot: the clock gate (IDT 0x30) = hg_isr, selector / gate type kept, the kernel handler saved in hg_kern, no timer / DPC',
      b.gate() == b.S['OCC_hg_isr'] and b.u32('OCC_hg_kern') == KERN and b.u32('OCC_hg_armed') == 1 and b.u32('OCC_hg_limit') == 10
      and struct.unpack('<HH', b.E.mem(IDT + HGV * 8 + 2, 4)) == (8, 0x8E00), (hex(b.gate()), b.calls))
b.present(599, ms=70000, mapgen=2)
check('599 Presents (60 s, map loaded): still pending', b.rec()[1] == 1)
b.present(1, ms=59000)
check('600 Presents but only 58 s since boot: still pending', b.rec()[1] == 1)
b.present(1, ms=70000, mapgen=0)
check('60 s + 600 Presents but no map load yet (menu not up): still pending', b.rec()[1] == 1)
b.present(1, mapgen=2)
check('60 s + 600 Presents + map load: healthy (state 0), written once', b.rec()[1] == 0 and b.u32('OCC_bg_on') == 2, b.rec())
w0 = len([x for x in b.fs.log if x[0] == 'open' and x[1].lower() == FLG]); b.present(50)
check('... no more flag writes after healthy', len([x for x in b.fs.log if x[0] == 'open' and x[1].lower() == FLG]) == w0)
healthy_disk = b.disk()
b = Boot(healthy_disk)
check('power cycle after a healthy run: a normal (pending) boot, no launch', b.rec()[1] == 1 and b.launched is None)

print('== #150: healthy at 60 s, then the end decides: only a crash-marked end (hg_crashed, the crash catcher before its relaunch) takes a strike')
HAVE_RELAUNCH = 'OCC_telem_relaunch_arm' in _syms
try: _flv = json.load(open(os.path.splitext(MAP)[0] + '.json'))['flags']['flavour']         # build.py's manifest: the flavour the build was made as
except Exception: _flv = None
EXPECT_RELAUNCH = _flv != 'playtest'                                                       # #164: every dev flavour but plain playtest compiles TELEM, hence the relaunch (unknown flavour: expect it)
check('the crash relaunch (OCC_telem_relaunch_arm) is built exactly where the flavour has TELEM (flavour %s)' % _flv, HAVE_RELAUNCH == EXPECT_RELAUNCH, (_flv, HAVE_RELAUNCH))
def mark_crash(b):
    """what the crash catcher's relaunch does: the real telem_relaunch_arm at PASSIVE (it calls the real hg_crashed, the real file layer).
    #164: plain playtest (no TELEM) has no relaunch: asm 70_crash.asm calls OCC_telem_relaunch_arm only under %ifdef TELEM, so hg_crashed is never called
    there and a crash takes no strike; the crash-marked-end cases run only where the relaunch exists (telem, study, ptagent)"""
    S_, E_ = b.S, b.E
    assert HAVE_RELAUNCH
    E_.w32(S_['OCC_telem_presents'], 1500); E_.w32(S_['OCC_telem_kexec_addr'], 0x1000); E_.w32(S_.get('OCC_tl_self_ldp') or S_['tl_self_ldp'], 0x80E10000)
    b.irql = 0; E_.call(S_['OCC_telem_relaunch_arm']); b.irql = 2
    assert E_.mu.reg_read(UC_X86_REG_EAX) & 0xFF == 1, 'telem_relaunch_arm refused: the test setup is wrong'
crash = mark_crash
hb = Boot({}); hb.present(600, ms=70000, mapgen=2); hd = hb.disk(); hd[GOOD] = b'GOODXBE'
po = Boot(hd); po.present(600, ms=70000, mapgen=2)                                         # owner playtest 1 ends: power-off / dashboard exit (no mark)
po2 = Boot(po.disk()); po2.present(600, ms=70000, mapgen=2)                                # playtest 2, the same
po3 = Boot(po2.disk())
check('power-off / dashboard exit sequence after healthy: no strike at any boot, never a fallback (3 boots)',
      all(x.launched is None and x.rec()[4] == 0 for x in (po, po2, po3)) and po.rec()[1] == po2.rec()[1] == 0 and po3.rec()[1] == 1, [x.rec() for x in (po, po2, po3)])
def flag_writes(b): return len([x for x in b.fs.log if x[0] == 'open' and x[1].lower() == FLG])
if not HAVE_RELAUNCH:
    print('  (no crash relaunch in this build: the crash-marked-end cases are skipped; #164)')
if HAVE_RELAUNCH:
    hp = Boot({}); n = flag_writes(hp); crash(hp)
    check('crash catcher before healthy is a no-op for the guard (state stays pending 1, no write)', hp.rec()[1] == 1 and flag_writes(hp) == n, hp.rec())
    hq = Boot({}); hq.present(600, ms=70000, mapgen=2); n = flag_writes(hq); hq.E.w32(hq.S['OCC_fx_busy'], 1); crash(hq); hq.E.w32(hq.S['OCC_fx_busy'], 0)
    check('crash catcher with a mod file call in flight (fx_busy): no flag write (a write there could hang)', flag_writes(hq) == n and hq.rec()[1] == 0, hq.rec())
if HAVE_RELAUNCH:
    hx = Boot({}); hx.present(600, ms=70000, mapgen=2); n = flag_writes(hx)
    hx.E.w32(hx.S['OCC_telem_presents'], 1500); hx.E.w32(hx.S['OCC_telem_kexec_addr'], 0x1000); hx.E.w32(hx.S.get('OCC_tl_self_ldp') or hx.S['tl_self_ldp'], 0x80E10000)
    hx.E.call(hx.S['OCC_telem_relaunch_arm']); r = hx.E.mu.reg_read(UC_X86_REG_EAX)   # irql 2: the 'E' 'X' relaunch from the XNet DPC
    check("emergency 'E' 'X' relaunch (DPC, DISPATCH): relaunches but writes no crash mark (no file call there): no strike later", r & 0xFF == 1 and flag_writes(hx) == n and hx.rec()[1] == 0, hx.rec())
c1 = Boot(hd); c1.present(600, ms=70000, mapgen=2)
if HAVE_RELAUNCH: crash(c1)
cr1 = c1.disk()                                                                           # without the relaunch: the plain healthy record (no mark)
if HAVE_RELAUNCH:
    check('crash after healthy: the catcher writes the crash mark (state 3), strikes unchanged', c1.rec()[1] == 3 and c1.rec()[4] == 0 and c1.u32('OCC_bg_on') == 3, c1.rec())
    c2 = Boot(cr1)
    check('1st crash-marked end after healthy: boots as itself (strike 1 of 2), pending', c2.launched is None and c2.rec()[1] == 1 and c2.rec()[4] == 1, (c2.launched, c2.rec()))
    c2.present(600, ms=70000, mapgen=2); c2d = c2.disk()
    check('... it reaches the menu again (healthy, state 0), the strike stays (not stable yet)', c2.rec()[1] == 0 and c2.rec()[4] == 1, c2.rec())
    npo = Boot(c2d)
    check('... a power-off / exit now (no mark) adds no strike', npo.launched is None and npo.rec()[1] == 1 and npo.rec()[4] == 1, (npo.launched, npo.rec()))
    crash(c2); c3 = Boot(c2.disk())
    check('2nd crash-marked end in a row (crash loop with a healthy minute each): falls back to good.xbe', c3.launched == DIR + b';good.xbe' and c3.rec()[3] == b'dev.xbe|' + TAG,(c3.launched, c3.rec()))
    cb = Boot(cr1); cb.present(600, ms=70000, mapgen=2); cb.present(1, ms=400000)               # a second run from the same crash-marked record, strike 1, healthy, then 300 s up
    check('stable run (300 s up): the strikes are forgiven', cb.rec()[4] == 0, cb.rec())
    crash(cb); fs1 = Boot(cb.disk())
    check('... so one more crash-marked end is strike 1 again, not the fallback', fs1.launched is None and fs1.rec()[4] == 1, fs1.rec())
    c4 = Boot(hd); c4.present(600, ms=70000, mapgen=2); crash(c4); c4.E.call(c4.S['OCC_hg_planned'])
    check('hg_planned after the crash mark does not overwrite it (the attempt already ended)', c4.rec()[1] == 3, c4.rec())
cp = Boot(cr1); cp.present(600, ms=70000, mapgen=2); cp.E.call(cp.S['OCC_hg_planned']); pd = cp.disk()
check('planned relaunch AFTER healthy: written as planned (state 2), strikes 0; the next boot is no strike',
      cp.rec()[1] == 2 and cp.rec()[4] == 0 and Boot(pd).launched is None and Boot(pd).rec()[1] == 1 and Boot(pd).rec()[4] == 0, cp.rec())
print('== #150: good.xbe takes strikes too: two crash-marked ends after healthy -> the dashboard')
g0 = Boot({}, leaf=b'good.xbe'); g0.present(600, ms=70000, mapgen=2); gpo = Boot(g0.disk(), leaf=b'good.xbe')
check('good.xbe: a power-off / exit after healthy takes no strike', gpo.launched is None and gpo.rec()[4] == 0 and 'RESET' not in gpo.calls, gpo.rec())
if HAVE_RELAUNCH:
    gpo.present(600, ms=70000, mapgen=2); crash(gpo); g1 = Boot(gpo.disk(), leaf=b'good.xbe')
    check('good.xbe: 1st crash-marked end after healthy: strike 1, boots as itself', g1.launched is None and 'RESET' not in g1.calls and g1.rec()[1] == 1 and g1.rec()[4] == 1, (g1.launched, g1.rec()))
    g1.present(600, ms=70000, mapgen=2); crash(g1); g2 = Boot(g1.disk(), leaf=b'good.xbe')
    check('good.xbe: 2nd crash-marked end in a row: dashboard by the cold reset, no launch, record cleared',
          'RESET' in g2.calls and g2.launched is None and ('HalReturnToFirmware', 2) not in g2.calls and g2.rec()[1] == 0 and not g2.rec()[2] and not g2.rec()[3] and g2.u32('OCC_bg_st') == 5,
          (g2.launched, g2.calls[-3:], g2.rec()))

print('== boot guard: the hanging build')
b = Boot({}); hung = b.disk()                                                          # boot never reaches healthy (power cycle)
hung_ng = dict(hung)
hung[GOOD] = b'GOODXBE'
b = Boot(hung)
check('my attempt still pending -> quick reboot (HalReturnToFirmware 2) into "<dir>;good.xbe", persistent page {0xFFFFFFFF, 0}',
      ('HalReturnToFirmware', 2) in b.calls and b.launched == DIR + b';good.xbe' and b.ldp_hdr == (0xFFFFFFFF, 0) and 'persist' in b.calls, (b.launched, b.calls))
r = b.rec()
check('... record written BEFORE the launch: state 0 (the fallback starts fresh), bad = me', r[1] == 0 and r[3] == b'dev.xbe|' + TAG and not r[2], r)
check('... the watchdog is still armed when the launch returns (boot on, unguarded: no new pending)', b.u32('OCC_bg_on') == 0 and b.gate() == b.S['OCC_hg_isr'])
check('#183 / #184 ... armed first (the gate is hg_isr while the launch page is prepared), the kernel handler back right at the quick reboot (no ISR of this image reachable across it), hg_isr again when it returns',
      b.gates == [('contig', b.S['OCC_hg_isr']), ('hrtf', KERN)] and b.gate() == b.S['OCC_hg_isr'] and b.u32('OCC_hg_armed') == 1 and b.u32('OCC_hg_limit') == 10 and b.u32('OCC_hg_kern') == KERN, (b.gates, b.calls))
fb = b.disk()
g = Boot(fb, leaf=b'good.xbe')
r = g.rec()
check('good.xbe boots: no re-trigger (no launch), pending = good.xbe, bad kept', g.launched is None and r[1] == 1 and r[2].startswith(b'good.xbe|') and r[3] == b'dev.xbe|' + TAG, r)
g.present(600, ms=70000, mapgen=2); gh = g.disk()
check('good.xbe healthy: state 0, bad kept', g.rec()[1] == 0 and g.rec()[3] == b'dev.xbe|' + TAG, g.rec())
b = Boot(gh)
check('next power cycle: dev.xbe (known bad, same tag) goes straight to good.xbe', b.launched == DIR + b';good.xbe', b.launched)
b = Boot(gh, tag=b'v9.99-new')
check('a redeployed dev.xbe (new tag) is a fresh attempt: no launch, pending, bad kept', b.launched is None and b.rec()[1] == 1 and b.rec()[2] == b'dev.xbe|v9.99-new', b.rec())
g = Boot(fb, leaf=b'good.xbe'); gp = g.disk()                                        # good.xbe hangs too
b = Boot(gp)
check('good.xbe never got healthy either -> dashboard by the COLD reset (task 096: no quick launch), record cleared first',
      'RESET' in b.calls and b.launched is None and ('HalReturnToFirmware', 2) not in b.calls and b.rec()[1] == 0 and not b.rec()[2] and not b.rec()[3]
      and b.u32('OCC_bg_st') == 4, (b.launched, b.calls[-3:], b.rec()))
check('#183 ... the watchdog was armed before the flag I/O (the cold reset ends everything: no stop needed)',
      b.u32('OCC_hg_armed') == 1 and b.gate() == b.S['OCC_hg_isr'], b.calls)
b2 = Boot(b.disk())
check('... a dashboard that autoboots dev.xbe gets a fresh try (no loop)', b2.launched is None and b2.rec()[1] == 1)
g = Boot(gp, leaf=b'good.xbe')
check('good.xbe itself pending (power cycle while good hung) and booted again: it is bad -> dashboard (cold reset), cleared (never good -> good)', 'RESET' in g.calls and g.launched is None and g.rec()[3] == b'', (g.launched, g.rec()))
b = Boot(hung_ng)
check('no good.xbe in the folder -> dashboard (cold reset, no quick launch), record cleared', 'RESET' in b.calls and b.launched is None and b.rec()[1] == 0 and not b.rec()[3] and b.u32('OCC_bg_st') == 5, (b.launched, b.rec()))
t = Boot({}, leaf=b'test.xbe', tag=b'v9.99-test'); tp = t.disk(); tp[GOOD] = b'G'
b = Boot(tp)
check('a deploy test.xbe that hung: dev.xbe (other image) boots normally, pending = dev', b.launched is None and b.rec()[2] == b'dev.xbe|' + TAG, b.rec())

print('== task 096: planned relaunches, core load, crash relaunch')
def kx_run(b, label):
    """run an asm path that ends in a reboot (never returns on HW): the emulator stops at the instruction limit / a fault"""
    try: b.E.call(b.S[label])
    except Exception: pass
b = Boot({}); HAVE_TELEM = 'telem_file_tick.nm' in b.S
if HAVE_TELEM:
    b.present(300, ms=30000, mapgen=2)                                                  # 30 s, 300 Presents: not healthy yet
    b.E.mu.mem_write(b.S['OCC_telem_launch_req'], b'\1'); n = len(b.calls)
    kx_run(b, 'telem_file_tick.nm')                                                     # PC 'X' (agent launch_net / deploy_net)
    r = b.rec()
    check("PC 'X' (launch_net) before healthy: the attempt is written as PLANNED (state 2) before telem_kexec runs", r[1] == 2 and r[2] == b'dev.xbe|' + TAG
          and b.u32('OCC_bg_on') == 3 and b.gate() == KERN and b.u32('OCC_hg_armed') == 0, (r, b.calls[n:n + 4], hex(b.gate())))
    pl = b.disk(); pl[GOOD] = b'GOODXBE'
    b2 = Boot(pl)
    check('... the relaunched dev.xbe boots NORMALLY (no fallback, no reset): pending again, not bad', b2.launched is None and 'RESET' not in b2.calls
          and b2.rec()[1] == 1 and not b2.rec()[3] and b2.u32('OCC_bg_st') == 2, (b2.launched, b2.rec()))
    b3 = Boot(b2.disk())
    check('... and a CRASH / hang after that relaunch still counts (the next boot falls back)', b3.launched == DIR + b';good.xbe', b3.launched)
    b = Boot({}); b.present(10, ms=5000, mapgen=2)
    b.E.mu.mem_write(b.S['OCC_telem_reboot_req'], b'\1')
    kx_run(b, 'telem_file_tick.nl')                                                     # PC cmd 5 reboot (cold -> dashboard)
    check('PC cmd 5 reboot before healthy: planned too (state 2); dev.xbe launched later from the dashboard boots normally',
          b.rec()[1] == 2 and Boot(dict(b.disk(), **{GOOD: b'G'})).launched is None, b.rec())
    b = Boot({}); b.present(600, ms=70000, mapgen=2); w0 = flag_writes(b)
    b.E.call(b.S['OCC_hg_planned'])
    check('planned relaunch after healthy (#150): one flag write, state 2 (the next boot is no crash strike)', flag_writes(b) == w0 + 1 and b.rec()[1] == 2)
    b = Boot({}); b.present(300, ms=30000, mapgen=2)
    kx_run(b, 'telem_kexec')                                                            # the crash catcher / emergency 'E' 'X' relaunch
    cr = b.disk(); cr[GOOD] = b'GOODXBE'
    check('crash-catcher relaunch (telem_kexec without hg_planned) before healthy: still pending -> the next boot falls back to good.xbe',
          b.rec()[1] == 1 and Boot(cr).launched == DIR + b';good.xbe', b.rec())
    g = Boot(fb, leaf=b'good.xbe'); g.present(100, ms=20000, mapgen=2)
    g.E.mu.mem_write(g.S['OCC_telem_launch_req'], b'\1'); kx_run(g, 'telem_file_tick.nm')
    b = Boot(g.disk())
    check("harness relaunch of dev.xbe FROM good.xbe (planned): not 'the fallback failed too' (no dashboard reset); dev is still known bad -> good.xbe",
          'RESET' not in b.calls and b.launched == DIR + b';good.xbe', (b.launched, b.calls[-3:]))
else:
    print('  (no telem network agent in this build: PC X / cmd 5 / telem_kexec cases skipped)')
hook = 'pt_coreload_hook' if 'pt_coreload_hook' in b.S else 'hg_coreload_hook' if 'hg_coreload_hook' in b.S else None
b = Boot({})
rel = struct.unpack('<i', b.E.mem(0x0BD6BA, 4))[0]
check("Halo's core_load call (0xBD6BA) goes through the mod's counting hook (%s)" % hook, hook and 0x0BD6B9 + 5 + rel == b.S[hook], hex(0x0BD6B9 + 5 + rel))
if not hook: print('  (no core_load hook symbol: the core-load cases below cannot run)')
b.present(600, ms=70000, mapgen=0)
check('core load: 60 s + 600 Presents, no map load, no core load: still pending', b.rec()[1] == 1)
if hook:
    b.E.call(b.S[hook]); b.present(1)
    check('... one core_load (scene restore) through the hook: counted (Halo core_load called), healthy (state 0)', 'core_load' in b.calls and b.u32('OCC_hg_coreld') == 1
          and b.rec()[1] == 0 and b.u32('OCC_bg_on') == 2, (b.u32('OCC_hg_coreld'), b.rec()))
    b = Boot({}); b.E.call(b.S[hook]); b.present(600, ms=30000, mapgen=0)
    check('... a core load still needs the 60 s', b.rec()[1] == 1)

print('== boot guard: off / no drive')
b = Boot(hung, ini=b'boot_guard=0\r\n')
check('boot_guard=0: no launch, flag untouched (still the old pending record)', b.launched is None and b.rec()[1] == 1 and b.u32('OCC_bg_st') == 1, b.rec())
b = Boot(hung, nowrite=True)
check('flag unwritable: the pending record is read, the fallback is NOT launched (it could loop), boots on', b.launched is None and ('HalReturnToFirmware', 2) not in b.calls, b.calls)
b = Boot({}, ro=True)
check('D: read-only, fresh: no guard (state 6), no launch, no fault', b.launched is None and b.u32('OCC_bg_st') == 6 and b.u32('OCC_bg_on') == 0)
b = Boot({}, ini=b'hang_s=0\r\n')
check('hang_s=0: watchdog off (the clock gate untouched), the boot guard still runs', b.gate() == KERN and b.u32('OCC_hg_armed') == 0 and b.rec()[1] == 1, b.calls)
b = Boot({}, gate=0x00400123)
check('#184 a clock gate that is not a kernel handler (stale / unknown): not armed, gate untouched, no fault', b.u32('OCC_hg_armed') == 0 and b.gate() == 0x00400123 and b.rec()[1] == 1)
b = Boot({}, gtype=0x0E00)
check('#184 the clock entry not a present 32-bit interrupt gate (P clear): not armed, gate untouched', b.u32('OCC_hg_armed') == 0 and b.gate() == KERN and b.rec()[1] == 1)

print('== watchdog: suspend rules')
b = Boot({}); W = b.S; E = b.E
def st(): return 'RESET' in b.calls
b.sec(30)
check('no heartbeat yet (before the first Present: Halo init, ui.map load): not within 30 s', not st())
pp = Boot({}); pp.sec(119)
check('#160 pre-Present stall (hg_beat == 0), 119 s from arm: not yet (limit hang_s x12 = 120 s)', 'RESET' not in pp.calls, pp.calls[-3:])
pp.sec(1)
check('#160 pre-Present stall: 120 s from arm fires once (the existing reset path, hg_fired 1)', 'RESET' in pp.calls and pp.u32('OCC_hg_fired') == 1, pp.calls[-3:])
pp = Boot({}); pp.E.w32(pp.S['OCC_hg_hold'], 1); pp.E.w32(pp.S['OCC_fx_busy'], 1); pp.sec(119)
ok119 = 'RESET' not in pp.calls; pp.sec(1)
check('#160 pre-Present with hg_hold + fx_busy set: still the 120 s limit (holds do not extend it)', ok119 and 'RESET' in pp.calls, pp.calls[-3:])
pp = Boot({}); pp.sec(100); pp.present(1); pp.sec(10)
ok10 = 'RESET' not in pp.calls; pp.sec(1)
check('#160 the first Present at 100 s ends the pre-Present count: the idle restarts and the normal 10 s limit applies from there', ok10 and 'RESET' in pp.calls, pp.calls[-3:])
pp = Boot({}, ini=b'hang_s=3\r\n'); pp.sec(35)
ok35 = 'RESET' not in pp.calls; pp.sec(1)
check('#160 hang_s=3: the pre-Present limit scales (36 s)', ok35 and 'RESET' in pp.calls)
pp = Boot({}, ini=b'hang_s=0\r\n'); pp.sec(500)
check('#160 hang_s=0: pre-Present stall never fires (watchdog off)', 'RESET' not in pp.calls)
pp = Boot({}); pp.sec(60); n0 = pp.u32('OCC_hg_idle')
check('#160 the idle count runs from arm time with beat 0 (hg_idle == 60 after 60 DPCs)', n0 == 60, n0)
b.present(1); b.sec(9)
check('9 s without a Present: not yet', not st())
b.present(1); b.sec(9); b.present(1); b.sec(9)
check('a Present every 9 s: never fires', not st())
for nm, setf, clr in (('hg_hold (map_load / core-slot copy)', lambda: E.w32(W['OCC_hg_hold'], 1), lambda: E.w32(W['OCC_hg_hold'], 0)),
                      ('fx_busy (a mod file call in flight)', lambda: E.w32(W['OCC_fx_busy'], 1), lambda: E.w32(W['OCC_fx_busy'], 0)),
                      ('core_save byte 0x2E36B5', lambda: E.mu.mem_write(0x2E36B5, b'\1'), lambda: E.mu.mem_write(0x2E36B5, b'\0')),
                      ('core_load byte 0x2E36B6', lambda: E.mu.mem_write(0x2E36B6, b'\1'), lambda: E.mu.mem_write(0x2E36B6, b'\0')),
                      ('precache byte 0x2E2CE0', lambda: E.mu.mem_write(0x2E2CE0, b'\1'), lambda: E.mu.mem_write(0x2E2CE0, b'\0'))):
    b.present(1); setf(); b.sec(59)
    ok = not st(); clr(); b.present(1)
    check('held by %s: 59 s without a Present -> no fire (limit x6)' % nm, ok)
b.present(1); E.w32(W['OCC_hg_hold'], 1); b.sec(61); E.w32(W['OCC_hg_hold'], 0)
check('held, but no Present for > 60 s: fires (a hung load / file call is still caught)', st(), b.u32('OCC_hg_fired'))
b = Boot({}); W = b.S; E = b.E
b.present(1); b.sec(1); b.sec(9)
ok9 = 'RESET' not in b.calls; b.sec(1)
check('10 s without a Present (default hang_s=10): fires once, jumps to the reset address', ok9 and 'RESET' in b.calls and b.u32('OCC_hg_fired') == 1, b.calls[-3:])
if 'OCC_telem_hang_rec' in W:
    captured = render_report(E.mem(W['OCC_tl_fatal_buf'], 3584))
    check('flight-recorder build: the catcher record was made (telem_kbc_n, code HANG text)', b.u32('OCC_telem_kbc_n') == 1 and captured.startswith(b'HANG WATCHDOG (task 093)')
          and b'code=474e4148' in captured and b'capture recorder_sp=' in captured, captured[:120])
    b = Boot({}); W = b.S; E = b.E; E.mu.mem_write(0x80F00000, bytes(0x1000)); E.w32(W['OCC_telem_kbc_page'], 0x80F00000)
    b.present(1); b.sec(12)
    h = struct.unpack('<4I', E.mem(0x80F00000, 16)); txt = E.mem(0x80F00010, h[1])
    import zlib
    check('... with the persistent page: magic B40K, length, CRC-32, the HANG text (next boot reports it like a bugcheck)', h[0] == 0x4B303442 and zlib.crc32(txt) & 0xFFFFFFFF == h[2]
          and render_report(txt).startswith(b'HANG WATCHDOG') and b'idle_s=0000000a' in txt
          and b'capture recorder_sp=' in render_report(txt), (hex(h[0]), txt[:80]))
b = Boot({}, ini=b'hang_s=3\r\n'); b.present(1); b.sec(4)
check('hang_s=3: fires after 3 s', 'RESET' in b.calls)
b = Boot({}); b.present(1); b.E.call(b.S['OCC_hg_stop']); b.sec(30)
check('hg_stop (before a quick reboot): the kernel handler back in the gate, limit 0; ticks through the gate and a stale hg_isr entry are inert', b.gate() == KERN and b.u32('OCC_hg_armed') == 0 and b.u32('OCC_hg_limit') == 0 and 'RESET' not in b.calls, b.calls[-4:])
b.sec(30, entry=b.S['OCC_hg_isr'])
check('... a stale hg_isr entered after hg_stop passes through (hg_limit 0: no reset)', 'RESET' not in b.calls and b.u32('OCC_hg_fired') == 0)
if 'telem_kexec' in b.S:
    b = Boot({}); n = len(b.calls)
    try: b.E.call(b.S['telem_kexec'])
    except Exception: pass
    check('telem_kexec stops the watchdog: the kernel handler back in the clock gate', b.gate() == KERN and b.u32('OCC_hg_armed') == 0, hex(b.gate()))
    # #183: hg_stop is the LAST step: `sti; call hg_stop; push 2; call [ptr_HalReturnToFirmware]` (KeCancelTimer needs IF=1)
    _k = b.E.mem(b.S['telem_kexec'], 0x200); _hs = b.S['OCC_hg_stop']; _e = None
    for _i in range(len(_k) - 5):
        if _k[_i] == 0xE8 and (b.S['telem_kexec'] + _i + 5 + struct.unpack('<i', _k[_i + 1:_i + 5])[0]) & 0xFFFFFFFF == _hs: _e = _i
    check('#183 telem_kexec: hg_stop is the single call right after sti and right before push 2 / HalReturnToFirmware',
          _e is not None and _k[_e - 1] == 0xFB and _k[_e + 5:_e + 9] == b'\x6A\x02\xFF\x15' and struct.unpack('<I', _k[_e + 9:_e + 13])[0] == b.S['ptr_HalReturnToFirmware'], _e)
print('== #183: the watchdog covers the boot-guard file I/O (armed before it) ')
b = Boot({}, hangio=True)
check('#183 flag open never returns: the boot did stop there, the watchdog is already armed (limit 10, clock gate = hg_isr)', b.hung and b.u32('OCC_hg_armed') == 1
      and b.gate() == b.S['OCC_hg_isr'] and b.u32('OCC_bg_on') == 0, b.calls)
b.E.w32(b.S['OCC_hg_reset'], RESET); b.sec(119)
ok119 = 'RESET' not in b.calls; b.sec(1)
check('#183 ... the clock ISR resets at the pre-Present limit (120 s); on main hg_arm sat behind the file I/O and was never reached', ok119 and 'RESET' in b.calls and b.u32('OCC_hg_fired') == 1, b.calls[-3:])
b = Boot({}, hangio=True, ini=b'hang_s=0\r\n'); b.sec(500)
check('#183 hang_s=0 with a hung flag open: still not armed (gate untouched), never resets', b.hung and b.gate() == KERN and 'RESET' not in b.calls, b.calls)
print('== #192: the boot path before the first Present: early arm, stage word, previous boot\'s stage')
def recx(b):                                                                          # the raw record: (len, stage, prev)
    d = b.fs.files.get(FLG); d = bytes(d[1]) if d else b''
    return (len(d),) + (struct.unpack('<II', d[92:100]) if len(d) >= 100 else (None, None))
b = Boot({}, hangini=True); b.sec(20)                                               # (a) on any build: a hang inside fx_ini_load (the ini's open never returns: the first D: access of the boot)
check('#192 (a) a hang inside fx_ini_load is reset within the default limit (20 s): the boot stopped there, the reset fired', b.hung and 'RESET' in b.calls, (b.hung, b.calls[-2:]))
if 'OCC_hg_early' not in _syms:
    check('#192 hg_early exists (kernel_init arms the watchdog before any D: I/O)', False, 'no OCC_hg_early in this build')
else:
    b = Boot({}, hangini=True)
    check('#192 (a) ini open never returns: the boot stopped inside fx_ini_load, the watchdog is already armed (limit 20, gate = hg_isr, stage 2), no hg_boot yet',
          b.hung and b.u32('OCC_hg_armed') == 1 and b.gate() == b.S['OCC_hg_isr'] and b.u32('OCC_hg_limit') == 20 and b.u32('OCC_hg_stage') == 2 and b.u32('OCC_hg_booted') == 0, (b.hung, b.u32('OCC_hg_stage')))
    b.sec(19)
    ok19 = 'RESET' not in b.calls; b.sec(1)
    check('#192 (a) ... no reset at 19 s, the reset at 20 s (flat default HG_BOOT_S, not the pre-Present x12 = 240 s), once', ok19 and 'RESET' in b.calls and b.u32('OCC_hg_fired') == 1, (b.calls[-3:], b.u32('OCC_hg_fired')))
    # the ini then read: its hang_s replaces the default
    b = Boot({}, ini=b'hang_s=3\r\n')
    check('#192 ini read: hang_s=3 adopted (limit 3, early phase over), still armed', b.u32('OCC_hg_limit') == 3 and b.u32('OCC_hg_early_ph') == 0 and b.u32('OCC_hg_armed') == 1)
    b.sec(35); ok35 = 'RESET' not in b.calls; b.sec(1)
    check('#192 ... the pre-Present x12 rule counts from the adoption: 36 s (not 20 s + 36)', ok35 and 'RESET' in b.calls)
    b = Boot({}); b.sec(15)
    ok15 = 'RESET' not in b.calls; b.sec(104); ok119 = 'RESET' not in b.calls; b.sec(1)
    check('#192 ini adopted (hang_s 10): the idle count restarts there, the pre-Present limit is 120 s from it (hg_idle fresh)', ok15 and ok119 and 'RESET' in b.calls, b.calls[-3:])
    b = Boot({}, ini=b'hang_s=0\r\n')
    check('#192 hang_s=0 in the ini: the early arm is undone (gate back to the kernel, armed 0), never resets', b.gate() == KERN and b.u32('OCC_hg_armed') == 0 and b.sec(500) is None and 'RESET' not in b.calls)
    # kernel_init's order, from its real bytes: stage 1 store, resolve_kernel_exports, hg_early, ..., ini_load, ..., stage 5 store, crash_init, stage 6 store
    k = b.E.mem(b.S['kernel_init'], 0x140); ev = []
    for i in range(len(k) - 10):
        if k[i] == 0xE8:
            t = (b.S['kernel_init'] + i + 5 + struct.unpack('<i', k[i + 1:i + 5])[0]) & 0xFFFFFFFF
            for nm in ('resolve_kernel_exports', 'OCC_hg_early', 'ini_load', 'crash_init'):
                if t == b.S[nm]: ev.append((i, nm))
        if k[i:i + 2] == b'\xC7\x05' and struct.unpack('<I', k[i + 2:i + 6])[0] == b.S['OCC_hg_stage']: ev.append((i, 'stage%d' % struct.unpack('<I', k[i + 6:i + 10])[0]))
    order = [n for _, n in sorted(ev)]
    check('#192 kernel_init (real bytes): stage 1, resolve_kernel_exports, hg_early, ini_load, stage 5, crash_init, stage 6',
          order == ['stage1', 'resolve_kernel_exports', 'OCC_hg_early', 'ini_load', 'stage5', 'crash_init', 'stage6'], order)
    # (b) the stage word on a normal boot
    b = Boot({})
    check('#192 (b) after ini_load: stage 4 (hg_boot done); the pending record on D: carries 3 (written inside hg_boot), prev 0 (no earlier record); 100 B',
          b.u32('OCC_hg_stage') == 4 and recx(b) == (100, 3, 0), (b.u32('OCC_hg_stage'), recx(b)))
    w0 = flag_writes(b); b.present(1)
    check('#192 (b) the first Present: stage 7, one record write carrying it (state stays pending)', b.u32('OCC_hg_stage') == 7 and recx(b) == (100, 7, 0) and b.rec()[1] == 1 and flag_writes(b) == w0 + 1, (recx(b), flag_writes(b) - w0))
    b.present(5, ms=30000); w1 = flag_writes(b)
    check('#192 (b) later Presents: no further write, stage stays 7', flag_writes(b) == w1 and b.u32('OCC_hg_stage') == 7)
    b.present(600, ms=70000, mapgen=2)
    check('#192 (b) healthy: stage 8, the record carries it (state 0)', b.u32('OCC_hg_stage') == 8 and recx(b) == (100, 8, 0) and b.rec()[1] == 0, recx(b))
    # (c) the next boot reports where the previous one stopped
    nxt = Boot(b.disk())
    check('#192 (c) next boot after a healthy run: its record says prev 8 (healthy), its own stage 3', recx(nxt) == (100, 3, 8), recx(nxt))
    s7 = Boot({}); s7.present(1); s7d = s7.disk()                                       # reached the first Present, then reset / power cycle
    n7 = Boot(s7d); good7 = dict(s7d); good7[GOOD] = b'GOODXBE'; f7 = Boot(good7)
    check('#192 (c) a boot that stopped after the first Present: the next boot reports prev 7 (also when it falls back to good.xbe: written before the launch)', recx(n7) == (100, 3, 7) and f7.launched == DIR + b';good.xbe' and recx(f7)[2] == 7, (recx(n7), recx(f7)))
    s3 = Boot({}); n3 = Boot(s3.disk())
    check('#192 (c) a boot that stopped before the first Present (record written at stage 3): prev 3', recx(n3) == (100, 3, 3), recx(n3))
    dd = Boot(gp, leaf=b'good.xbe')
    check('#192 (c) the dashboard path (the fallback hung too: cleared record, cold reset) still carries prev (3)', 'RESET' in dd.calls and recx(dd) == (100, 3, 3), (dd.calls[-2:], recx(dd)))
    # the host side reads the same bytes
    import deploy_safety as _DS
    raw = bytes(n7.fs.files[FLG][1]); pr = _DS.parse_boot_flg(raw)
    check('#192 (c) tools/deploy_safety.parse_boot_flg (BOOT_RECORD of crash_test_job --recover): stage 3, prev_stage 7 ("first Present")', pr.get('stage') == 3 and pr.get('prev_stage') == 7 and 'first Present' in pr.get('prev_stage_text', ''), pr)
    # compatibility: a 92 B record (before #192) is read as it is (state / strikes honoured), the stage fields 0; an 88 B one is still torn
    fk = [k for k in hung if k.lower() == FLG][0]                                       # (the disk's key keeps the path's own case)
    old = dict(hung); old[fk] = old[fk][:92]
    o = Boot(dict(old, **{GOOD: b'GOODXBE'}))
    check('#192 compat: a 92 B pending record of an older build is honoured (own attempt pending -> good.xbe), prev 0, rewritten at 100 B', o.launched == DIR + b';good.xbe' and recx(o) == (100, 3, 0), (o.launched, recx(o)))
    old88 = dict(hung); old88[fk] = old88[fk][:88]; o = Boot(dict(old88, **{GOOD: b'GOODXBE'}))
    check('#192 compat: an 88 B record still reads as torn (cleared once: a normal boot)', o.launched is None and o.rec()[1] == 1, o.launched)
print('\nALL OK' if not fails else 'FAILED: %d (%s)' % (len(fails), '; '.join(fails)))
sys.exit(1 if fails else 0)
