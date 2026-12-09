#!/usr/bin/env python3
"""v2.15 TELEMETRY tests (src/dev/telem.c + src/dev/62_telem.asm). Needs a --telem build.
usage: emu_telem.py builds/<tag>.xbe builds/<tag>.map

STALE since #634 (S9): the console no longer reads PC commands on UDP 7720 (only the H hello / P ping answer is left) and no longer pushes
telemetry batches to the PC (xbx pulls them over xl, src/dev/xl/xs.c). This file still tests those packets (the stream, 'C' commands,
K code poke, U upload, X kexec, L map, F scene, Y / G, I pad input, E emergency channel) and fails from the "capture, ring, hello, stream"
section on. It needs a rewrite against the xl ops (or retiring with the Python emulators): follow-up of #634, not part of its done-when.

Winsock stubs stand in for the XNET section; packets the console 'sends' are collected, packets the PC
'sends' are queued for recvfrom. The file fallback goes through the same Nt* stubs as emu_dbg."""
import sys, struct, os, re, json
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
try: BUILD_TAG = json.load(open(os.path.splitext(sys.argv[1])[0] + '.json'))['tag'].encode()   # task 098: the tag build.py gave this build
except (OSError, ValueError, KeyError): BUILD_TAG = os.path.splitext(os.path.basename(sys.argv[1]))[0].encode()
import tempfile
_OUT = os.environ.get('EMU_OUT') or tempfile.mkdtemp(prefix='emu_telem_')  # telem_stream.bin / telem_file.bin (for tools/telem_parse.py); the gate sets EMU_OUT
os.makedirs(_OUT, exist_ok=True)
if not os.environ.get('EMU_OUT'): print('scratch output dir:', _OUT)
# virtual TSC (as emu_fps): RDTSC in the listed functions -> INT 0x80 -> E.T (+50 per read so spins advance)
E.T = 10 ** 9
def _virt_tsc(fns):
    from capstone import Cs, CS_ARCH_X86, CS_MODE_32
    md = Cs(CS_ARCH_X86, CS_MODE_32)
    for f in fns:
        a = S[f]
        for i in md.disasm(bytes(E.mu.mem_read(a, 0x1000)), a):
            if i.mnemonic == 'rdtsc': E.mu.mem_write(i.address, b'\xcd\x80')
            if i.mnemonic == 'rdpmc': E.mu.mem_write(i.address, b'\xcd\x81')   # telem13: virtual PMCs (E.PMC)
            if i.mnemonic == 'ret' and i.address > a + 8: break
E.PMC = [0, 0]
def _intr(uc, n, ud):
    if n == 0x81:
        v = E.PMC[uc.reg_read(UC_X86_REG_ECX) & 1]; uc.reg_write(UC_X86_REG_EAX, v & 0xffffffff); uc.reg_write(UC_X86_REG_EDX, v >> 32); return
    assert n == 0x80, (n, hex(uc.reg_read(UC_X86_REG_EIP)))
    uc.reg_write(UC_X86_REG_EAX, E.T & 0xffffffff); uc.reg_write(UC_X86_REG_EDX, E.T >> 32); E.T += 50
# 048i: INT 0x80 is done in C (tests/uc_native.py intr_tsc: exactly the 0x80 branch above, was 6.4M Python calls); _intr
# still gets every other interrupt. E.T is the C counter (a property, read and written as before).
_tsc = uc_native.intr_tsc(E.mu, _intr, 0x80, 50, E.T); del E.T
type(E).T = property(lambda s: _tsc.t, lambda s, v: setattr(_tsc, 't', v))
E.virt_tsc = _virt_tsc
_syms = os.path.splitext(sys.argv[2])[0] + '.syms'                 # the build's own C symbols (build.py writes it next to the .map)
if not os.path.exists(_syms): sys.exit('emu_telem: %s missing: the build\'s C symbols are required (tools/build.py writes <tag>.syms next to <tag>.map)' % _syms)
for _l in open(_syms):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
if 'OCC_telem_on' not in S:
    print('not a --telem build (no OCC_telem_on): nothing to test'); sys.exit(0)
ok_all = True
def check(name, cond, info=''):
    global ok_all
    ok_all &= bool(cond); print('  %-62s %s %s' % (name, 'OK' if cond else 'FAIL', info))

E.call(S['apply_static_patches'])
print('static mismatches', E.r32(S['static_patch_mismatches']))
check('telem10: udp_input / ip_output entry JMPs into the cave, sendto broadcast allowed',
      E.mem(0x1B2592, 1) == b'\xe9' and E.r32(0x1B2593) == (S['tl_udpin'] - 0x1B2597) & 0xffffffff
      and E.mem(0x1B2BAD, 1) == b'\xe9' and E.r32(0x1B2BAE) == (S['tl_ipout'] - 0x1B2BB2) & 0xffffffff and E.mem(0x1B134C, 2) == b'\xeb\x07')
check('telem1-9 patches gone (0x122E00 bypass flag, 0x1B2BCA secure wrap)', E.mem(0x122E00, 2) == b'\xc6\x44' and E.mem(0x1B2BCA, 2) == b'\x74\x35')

# ---- wiring ----
pmc_init = []; E.stubs[S['OCC_pf_pmc_boot']] = ('pf_pmc_boot', 0, lambda a: pmc_init.append(1))   # (WRMSR: not in unicorn)
E.call(S['telem_boot'])
check('telem_boot programs the PMCs (telem13)', pmc_init == [1])
check('185 GEAA wait clock uses the cumulative GPU-only union', E.r32(S['OCC_gpu_wait_src']) == S['g_gw_gpu'])
# xboxkrnl export table (kx_export): MmIsAddressValid (174) for peek / poke (telem19); the telem11 section adds more
E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000); E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x1C, 0x2000)
E.w32(0x80012000 + 4 * 173, 0x80030AE0 - 0x80010000)
E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: 1 if (0x10000 <= a[0] < 0x445000 or 0x80000000 <= a[0] < 0x81000000) else 0)
SRC = S['OCC_tl_src']
check('telem_boot: retired pacing sources zero / late / wait_all / slow_pm / ab0 (PLAY; task 068: seam_ctr_rb)',
      E.r32(SRC) == 0 and E.r32(SRC + 4) == S['g_tl_late'] and E.r32(SRC + 24) == 0 and E.r32(SRC + 16) == 0 and E.r32(SRC + 28) == 0 and E.r32(SRC + 48) == 0
      and E.r32(SRC + 36) == S['g_wait_all'] and E.r32(SRC + 44) == S['g_slow_pm'] and E.r32(SRC + 56) == S.get('OCC_seam_ctr_rb', S['OCC_telem_play_on']))   # telem12: slot 0 = PLAY; task 068: the SEAM contrast mode byte
check('task 077: no BACK+L3 / BACK+R3 A/B slots: slots 3 / 4 reported unused (0), telem_on is driven by symbol / PC command only', E.r32(SRC + 64) == 0 and E.r32(SRC + 68) == 0 and S['OCC_telem_on'] not in (E.r32(S['ab_slots']), E.r32(S['ab_slots'] + 8)))

# Task 117 audit: the retired pad controls stay inert on every port, in either
# press order, with PC capture / REC / PLAY and the debug mask already on or off.
_controls = ('OCC_telem_on', 'OCC_telem_rec_on', 'OCC_telem_play_on', 'OCC_seam_dbg')
_saved = [E.mem(S[n], 4 if n == 'OCC_seam_dbg' else 1) for n in _controls]
_retired_ok = True
for _on in (0, 1):
    for _n, _v in zip(_controls, _saved): E.mu.mem_write(S[_n], bytes([_on]) + bytes(len(_v) - 1))
    for _port in range(4):
        for _button in (0, 1, 2, 3, 5, 6, 7, 8, 14, 15):  # A B X Y WHITE LT RT UP L3 R3 (BACK = 13)
            for _back, _key in ((5, 1), (1, 5), (5, 5)):
                _pad = bytearray(16); _pad[13] = _back; _pad[_button] = _key
                E.mu.mem_write(0x276A5C + _port * 0x28 + 0x10, bytes(_pad))
                E.call(S['popts_hotkey'])
                _retired_ok &= all(E.mem(S[n], len(v)) == bytes([_on]) + bytes(len(v) - 1) for n, v in zip(_controls, _saved))
            E.mu.mem_write(0x276A5C + _port * 0x28 + 0x10, bytes(16))
for _n, _v in zip(_controls, _saved): E.mu.mem_write(S[_n], _v)
check('117: retired BACK combos never toggle capture / REC / PLAY / debug mask (4 ports, both press orders, on/off)', _retired_ok)

# #511 (D-arch-156): popts_hotkey's occ_on_tick: the main menu (map type 2) never culls; GEAA forces 2 on a map; the OCCLUSION CULLING setting applies on change only
_mt, _on, _so, _sm = 0x2DEA24, S['OCC_g_occ_on'], S['set_occ'], S['OCC_g_seam_menu']
def _occ(mt, so, sm, poke=None):
    E.mu.mem_write(_mt, struct.pack('<H', mt)); E.mu.mem_write(_so, bytes([so])); E.mu.mem_write(_sm, bytes([sm]))
    if poke is not None: E.mu.mem_write(_on, bytes([poke]))
    E.call(S['popts_hotkey']); return E.mem(_on, 1)[0]
_o = []
for _so_v in (0, 1):
    for _sm_v in (0, 1):
        _o.append(_occ(2, _so_v, _sm_v, 2) == 0 and _occ(2, _so_v, _sm_v, 1) == 0)       # the menu: 0 every tick, even over a poke
check('511: map type 2 (main menu) -> g_occ_on 0 for set_occ 0/1 x GEAA on/off, every tick', all(_o))
check('511: map + GEAA -> 2 (set_occ 0 and 1), every tick', _occ(0, 0, 1, 0) == 2 and _occ(1, 1, 1, 0) == 2)
_occ(0, 1, 0)                                                      # GEAA left: set_occ re-applied
_a = _occ(0, 0, 0)                                                 # set_occ changed 1 -> 0: applied once
_b = _occ(0, 0, 0, 1)                                              # a telemetry poke sticks (no change of set_occ)
_c = _occ(0, 1, 0)                                                 # changed back: applied
check('511: map + set_occ change -> applied once, a poke of g_occ_on sticks', _a == 0 and _b == 1 and _c == 2)
check('511: menu -> map re-applies set_occ (0 and 1), GEAA left re-applies', _occ(2, 0, 0) == 0 and _occ(0, 0, 0, 2) == 0 and _occ(2, 1, 0) == 0 and _occ(0, 1, 0) == 2
      and _occ(0, 0, 1) == 2 and _occ(0, 0, 0) == 0)
_occ(0, 1, 0, 2)

# ---- Winsock stubs ----
sent = []; inbox = []; sockets = []; binds = []; ioctls = []
E.stubs[0x1B102C] = ('socket', 3, lambda a: sockets.append(a) or 0x80E3A000)   # XNet handles are kernel pointers (HW 10-23: 'negative')
E.stubs[0x1B0D13] = ('bind', 3, lambda a: binds.append(E.mem(a[1], a[2])) or 0)
E.stubs[0x1B01B9] = ('ioctlsocket', 3, lambda a: ioctls.append((a[1], E.r32(a[2]))) or 0)
E.stubs[0x1B1572] = ('closesocket', 1, None)
beacons = []
def sendto(a):
    d = E.mem(a[1], a[2])
    if d[4:5] == b'B': beacons.append((d, E.mem(a[4], 16))); return a[2]
    sent.append((d, E.mem(a[4], 16))); return a[2]
E.stubs[0x1B158C] = ('sendto', 6, sendto)
# telem11: datagrams go out raw (XNet TX queue 0x1B3FE9, thiscall pkt, next hop); collect them the same way
XI = 0x7F0000; E.mu.mem_map(XI, 0x10000); E.mu.mem_write(XI + 0x1C0, bytes.fromhex('0050f2c0ffee')); E.w32(0x262A78, XI)
E.w32(0x1D66B8, EMU_STUB + 0xE6B8); E.stubs[EMU_STUB + 0xE6B8] = ('KfRaiseIrql', 0, lambda a: 0)
E.w32(0x1D66B4, EMU_STUB + 0xE6B4); E.stubs[EMU_STUB + 0xE6B4] = ('KfLowerIrql', 0, None)
txdone = []
def txq(a):
    pkt = a[0]; ip = E.r32(pkt); ln = struct.unpack('<H', E.mem(pkt + 4, 2))[0]
    d = E.mem(ip + 28, ln - 28); to = struct.pack('<HH', 2, struct.unpack('<H', E.mem(ip + 22, 2))[0]) + E.mem(ip + 16, 4) + bytes(8)
    if d[4:5] == b'B': beacons.append((d, to))
    else: sent.append((d, to))
    txdone.append(pkt); E.mu.mem_write(pkt - 4, b'\0')          # XNet's completion frees the slot
E.stubs[0x1B3FE9] = ('xnet_tx_queue', 2, txq)
def recvfrom(a):
    if not inbox: return 0xFFFFFFFF
    data, frm = inbox.pop(0); E.mu.mem_write(a[1], data[:a[2]]); E.mu.mem_write(a[4], frm); E.w32(a[5], 16)
    return min(len(data), a[2])
E.stubs[0x1B157D] = ('recvfrom', 6, recvfrom)
E.mu.mem_map(0x600000, 0x100000)
pool = [0x600000]                                # next free (ring 266 KB, peek reply, rx, tx slots, upload 64 KB)
big = [0x2000000]; E.mu.mem_map(0x2000000, 0x1000000)
def _exalloc(a):                                       # bump allocator: ring first (the test checks 0x600000)
    if a[0] > 0x80000: r = big[0]; big[0] += (a[0] + 0xFFFF) & ~0xFFFF; return r   # telem12 1 MB record buffers
    r = pool[0]; pool[0] = (pool[0] + a[0] + 0xFFFF) & ~0xFFFF; return r
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, _exalloc)
PC = struct.pack('<HH4s8x', 2, struct.unpack('>H', struct.pack('<H', 40000))[0], bytes([192, 168, 1, 50]))
def hello(ip=None): inbox.append((b'HTLM' + b'H' + (bytes(ip) if ip else b''), PC))
def cmd(c, v): inbox.append((b'HTLM' + b'C' + bytes([c, 0, 0]) + struct.pack('<I', v), PC))

# ---- frames through gov_step (what the game does every frame) ----
TPU = 1400
E.w32(S['OCC_gov_tsc_us'], TPU); E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(S['g_loading_override'], 0)
E.virt_tsc(['OCC_dev_begin', 'OCC_dev_end', 'gov_step', 'telem_burn', 'telem_burn_pt', 'OCC_pf_tl_pmc', 'OCC_pf_pmc_rd'] + (['OCC_gov_frame'] if 'OCC_telem_gov_cost' in S else []))
E.mu.mem_write(S['g_occ_on'], b'\2'); E.mu.mem_write(S['g_popts_on'], b'\1'); E.mu.mem_write(S['g_popts_mask'], b'\xff'); E.call(S['popts_update'])
E.mu.mem_write(S['set_fps'], b'\0')
E.mu.mem_write(S['g_tl_late'], b'\1')
E.mu.mem_write(0x271550, struct.pack('<3f', 1.5, -2.5, 3.25))
def frame(cpu_ms=20.0, gpu_ms=12.0, gw_ms=0.0, frame_ms=33.37, lim_ms=5.0):
    E.w32(S['g_wait_all'], (E.r32(S['g_wait_all']) + int((frame_ms - cpu_ms) * 1000 * TPU)) & 0xffffffff)
    E.w32(S['g_gw_gpu'], (E.r32(S['g_gw_gpu']) + int(gw_ms * 1000 * TPU)) & 0xffffffff)
    E.w32(S['g_gpu_fr_us'], int(gpu_ms * 1000)); E.w32(S['g_pw_wait'], int(lim_ms * 1000 * TPU))
    E.call(S['gov_step'], eax=int(frame_ms * 1000 * TPU))

print('== socket lifecycle')
E.mu.mem_write(0x2F93C4, b'\0')                 # Halo's network not up yet
for _ in range(3): frame()
check('no socket before Halo reports the network up', not sockets)
E.mu.mem_write(0x2F93C4, b'\1')
frame()
check('socket(AF_INET, SOCK_DGRAM, UDP) once the net is up', sockets == [(2, 2, 17)])
check('bound to 0.0.0.0:7720, non-blocking', binds and binds[0][:4] == struct.pack('<HH', 2, struct.unpack('>H', struct.pack('<H', 7720))[0]) and ioctls == [(0x8004667E, 1)])
for _ in range(5): frame()
check('socket created once', len(sockets) == 1)

print('== capture, ring, hello, stream')
E.mu.mem_write(S['OCC_telem_on'], b'\1')
for _ in range(40): frame()
check('no beacon (setsockopt not linked: broadcast impossible)', not beacons)
check('no PC heard: nothing sent, batches go to the ring', not sent and E.r32(S['OCC_telem_ring_n']) >= 2 and E.r32(S['OCC_telem_ring_ptr']) == 0x600000 + (32 if 'OCC_fr_guard_step' in S else 0))
hello()
for _ in range(1): frame()
check('hello -> client remembered (ip in telem_stat[1])', E.r32(S['OCC_telem_stat'] + 4) == struct.unpack('<I', bytes([192, 168, 1, 50]))[0])
check('plain hello leaves telem_my_ip unset', E.r32(S['OCC_telem_my_ip']) == 0)
hello([192, 168, 1, 130]); frame()
check('hello + u32 -> telem_my_ip = 192.168.1.130 (console source IP)', E.mem(S['OCC_telem_my_ip'], 4) == bytes([192, 168, 1, 130]))
for _ in range(40): frame()
nb = len(beacons)
PCB = struct.pack('<HH', 2, struct.unpack('>H', struct.pack('<H', 7720))[0]) + b'\xff\xff\xff\xff' + PC[8:]   # 255.255.255.255:7720 (XNet cannot unicast; PC rx socket on 7720)
check('batches streamed to 255.255.255.255:7720', len(sent) >= 2 and all(to == PCB for p, to in sent if p[4] == 5))
for k in range(130):
    if k % 30 == 0: hello()                    # the PC hellos once a second
    frame()
check('still no beacon', len(beacons) == nb)
pkt = next(p for p, _ in sent if p[4] == 5)   # (sent[0] is the pong to the hello since telem11)
magic, ver, n, bseq, tpu = struct.unpack_from('<IHHII', pkt, 0)
check('batch header: magic HTLM, ver 5 (task 056: GL_N 8), 16 records, tsc_per_us', magic == 0x4D4C5448 and ver == 5 and n == 16 and tpu == TPU and len(pkt) == 16 + 16 * 64)
recs = [pkt[16 + 64 * i: 16 + 64 * (i + 1)] for i in range(n)]
types = [r[0] for r in recs]
print('  record types in the first streamed batch:', types)
fr = next(r for r in recs if r[0] == 1)
t, pace_n, late, flags, seq, frame_us, cpu_us, gw_us, gpu_us, wait_us, lim_us, pb_pm, pb_ema, target_us = struct.unpack_from('<4BI6I3H', fr, 0)   # TL_VER 5 (task 056): target_us is a u16 after pb_ema
lv = fr[38:46]; allow, mapt = fr[46], late >> 6; late &= 0x3F; slow8 = 8; met0, met1 = struct.unpack_from('<HH', fr, 48); cam = struct.unpack_from('<3f', fr, 52)
print('  frame rec: pace_n %d late %d flags %02x frame %d cpu %d gw %d gpu %d target %d wait %d lim %d pm %d ema %d lv %s allow %d slow8 %d cam %s' % (pace_n, late, flags, frame_us, cpu_us, gw_us, gpu_us, target_us, wait_us, lim_us, pb_pm, pb_ema, list(lv), allow, slow8, cam))
check('frame record = gov_frame inputs (frame 33370 cpu 20000 gpu 12000 target 33333)', frame_us == 33370 and abs(cpu_us - 20000) <= 1 and gpu_us == 12000 and target_us == 33333)
check('frame record: retired pacing fields/flags zero, late 1, lim 5000 us', pace_n == 0 and late == 1 and pb_pm == 0 and pb_ema == 0 and flags & 96 == 0 and lim_us == 5000)
check('frame record flags: active, occ on, gov on; slow8 = 8 (off); camera', flags & 1 and flags & 16 and not flags & 64 and flags & 128 and slow8 == 8 and cam == (1.5, -2.5, 3.25))
check('allow mask = light clip + 2 ADAPTIVE QUALITY levers (0x16; bit 0 GL_OCC reserved since gov12 M0, task 021: the culler is never a lever; bit 3 GL_SPEC reserved since task 009; the gov9 shadow LOD bit 6 is masked by gov_frame unless gov_shd_en; no resolution lever outside DYNAMIC RESOLUTION)', allow & 0x3F == 0x16)
wins = [r for p, _ in sent if p[4] == 5 for r in [p[16 + 64 * i: 16 + 64 * (i + 1)] for i in range(struct.unpack_from('<H', p, 6)[0])] if r[0] == 2]
check('governor window records interleaved (one per 0.5 s)', len(wins) >= 1)
if wins:
    w = wins[-1]; wt, bn, state, lever, wseq, wcpu, wgpu, wlim, wtgt, se, base = struct.unpack_from('<4BI6I', w, 0)
    print('  window rec: bn %d state %d lever %d cpu %d gpu %d lim %d target %d se %d base %d lv %s' % (bn, state, lever, wcpu, wgpu, wlim, wtgt, se, base, list(w[32:39])))
    check('window record: CPU-bound (bn 1), cpu ~20000, target 33333', bn == 1 and abs(wcpu - 20000) <= 2 and wtgt == 33333)
evs = [r for p, _ in sent if p[4] == 5 for r in [p[16 + 64 * i: 16 + 64 * (i + 1)] for i in range(struct.unpack_from('<H', p, 6)[0])] if r[0] == 3]
check('client event recorded', any(r[1] == 3 for r in evs))

print('== D-arch-156: the main menu is governed, reset at each menu <-> map boundary, a loading screen is frozen')
LV1 = S['OCC_gov_lv'] + 4
E.mu.mem_write(0x2DEA24, struct.pack('<H', 2)); frame()                                  # map 0 -> 2 (the boundary frame resets)
check('map type 2 (main menu): frame is active (target passed on)', E.r32(S['OCC_gov_pf_tgt']) == 33333, E.r32(S['OCC_gov_pf_tgt']))
E.w32(LV1, 2); frame()
check('menu frame without a boundary: levers kept', E.r32(LV1) == 2, E.r32(LV1))
E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); E.w32(LV1, 2); frame()
check('map type 2 -> 0 (menu to map): gov_reset, levers back to 0', E.r32(LV1) == 0, E.r32(LV1))
E.w32(LV1, 2); frame()
check('map frame without a boundary: levers kept', E.r32(LV1) == 2, E.r32(LV1))
E.mu.mem_write(0x2DEA24, struct.pack('<H', 2)); frame()
check('map type 0 -> 2 (map to menu): gov_reset, levers back to 0', E.r32(LV1) == 0, E.r32(LV1))
E.w32(S['g_loading_override'], 1); frame()
check('loading override on the menu: frame inactive (target 0)', E.r32(S['OCC_gov_pf_tgt']) == 0, E.r32(S['OCC_gov_pf_tgt']))
E.w32(S['g_loading_override'], 0); E.mu.mem_write(0x2DEA24, struct.pack('<H', 0)); frame()

print('== commands from the PC')
cmd(1, 1910); frame()
check('cmd 1: slow factor -> g_slow_pm 1910', E.r32(S['g_slow_pm']) == 1910)
cmd(1, 99999); frame()
check('cmd 1: clamped to 4000', E.r32(S['g_slow_pm']) == 4000)
if 'OCC_telem_applied' in S:
    rr = []; E.stubs[S['res_request_for_map']] = ('res_request_for_map', 0, lambda a_: rr.append(1) or 0)
    E.mu.mem_write(S['set_dyn_sp'], b'\1'); n0 = E.r32(S['OCC_telem_applied'])
    cmd(14, 0); frame(); E.call(S['telem_file_tick'])
    check('telem20 cmd 14: settings applied on the game thread (res_request_for_map once, telem_applied + 1)', rr == [1] and E.r32(S['OCC_telem_applied']) == n0 + 1 and E.mem(S['OCC_telem_apply_req'], 1) == b'\0')
    E.call(S['telem_file_tick']); check('telem20 cmd 14: only once per command', rr == [1])
    E.mu.mem_write(S['set_dyn_sp'], b'\0'); del E.stubs[S['res_request_for_map']]
cmd(1, 1000); frame()
AB1 = E.r32(S['ab_slots'] + 8)                  # task 098: slot 1's byte as the build has it (task 068: telem slot 1 = SEAM outlines, no longer REC)
pe = E.mem(AB1, 1)[0]; cmd(2, 1); frame()
check('cmd 2: toggles A/B slot 1', E.mem(AB1, 1)[0] == pe ^ 1)
cmd(4, 1 | (pe << 8)); frame()
check('cmd 4: sets A/B slot 1 back', E.mem(AB1, 1)[0] == pe)
n0 = len(sent); inbox.append((b'HTLMP', PC)); frame()
pong = [p for p, _ in sent[n0:] if p[4:5] == b'p']
check('ping -> pong with telem_stat + state', len(pong) == 1 and len(pong[0]) >= 25 and struct.unpack_from('<I', pong[0], 21)[0] & 1 == 1)
E.w32(S['g_slow_pm'], 1234)
n0 = len(sent); inbox.append((b'HTLMM' + struct.pack('<II', S['g_slow_pm'], 4), PC)); frame()
pk = [p for p, _ in sent[n0:] if p[4:5] == b'm']
check('peek: M addr len -> m addr + bytes (g_slow_pm = 1234)', len(pk) == 1 and pk[0][5:9] == struct.pack('<I', S['g_slow_pm']) and pk[0][9:] == struct.pack('<I', 1234))
n0 = len(sent); inbox.append((b'HTLMW' + struct.pack('<II', S['g_slow_pm'], 4) + struct.pack('<I', 777), PC)); frame()
pk = [p for p, _ in sent[n0:] if p[4:5] == b'w']
check('poke: W addr len data -> written, w + read-back', E.r32(S['g_slow_pm']) in (777,) or (len(pk) == 1 and pk[0][9:13] == struct.pack('<I', 777)), E.r32(S['g_slow_pm']))
E.w32(S['g_slow_pm'], 1234)
n0 = len(sent); inbox.append((b'HTLMM' + struct.pack('<II', 0x100, 4), PC)); frame()
check('peek below 0x10000 refused (empty reply, telem19)', all(len(p) == 9 for p, _ in sent[n0:] if p[4:5] == b'm'))
n0 = len(sent); inbox.append((b'HTLMM' + struct.pack('<II', S['g_slow_pm'], 5000), PC)); frame()
pk = [p for p, _ in sent[n0:] if p[4:5] == b'm']
check('peek clamped to 1024 bytes', len(pk) == 1 and len(pk[0]) == 9 + 1024)
n0 = len(sent); inbox.append((b'HTLMM' + struct.pack('<II', 0x90000000, 16), PC)); frame()
pk = [p for p, _ in sent[n0:] if p[4:5] == b'm']
check('telem19: peek of an unmapped page -> empty reply, no access (MmIsAddressValid)', len(pk) == 1 and len(pk[0]) == 9)
print('== code poke (K packet: CR0.WP cleared around the store) and the refusal of a plain W into read-only code')
from unicorn.x86_const import UC_X86_REG_CR0, UC_X86_REG_EFLAGS
from unicorn import UC_HOOK_MEM_WRITE
CODE_VA, CODE_STOCK = 0x64F90, bytes.fromhex('83ec508b5424')
try: E.mu.mem_read(CODE_VA, 6)
except Exception: E.mu.mem_map(0x64000, 0x1000)               # the stock .text page (the emulator may not carry the stock image)
E.mu.mem_write(CODE_VA, CODE_STOCK)
PNP = 0x1E0000                                                 # a page inside [0x10000, 0x1F1260) (.rdata) made NOT PRESENT for the status-2 checks
def kpoke(addr, data, ln=None):
    n0 = len(sent); inbox.append((b'HTLMK' + struct.pack('<II', addr, len(data) if ln is None else ln) + data, PC)); frame()
    r = [p for p, _ in sent[n0:] if p[4:5] == b'k']; return r[0] if len(r) == 1 else None
def wpoke(addr, data):
    n0 = len(sent); inbox.append((b'HTLMW' + struct.pack('<II', addr, len(data)) + data, PC)); frame()
    r = [p for p, _ in sent[n0:] if p[4:5] == b'w']; return r[0] if len(r) == 1 else None
cr0_before = E.mu.reg_read(UC_X86_REG_CR0) | 0x10000; E.mu.reg_write(UC_X86_REG_CR0, cr0_before)
E.mu.reg_write(UC_X86_REG_EFLAGS, E.mu.reg_read(UC_X86_REG_EFLAGS) | 0x200); fl_before = E.mu.reg_read(UC_X86_REG_EFLAGS)   # interrupts on before the poke
code_stores = []                                               # (address, CR0, EFLAGS) at every store into the code bytes (Unicorn has no paging: WP is observed, not enforced)
def _code_store(uc, access, addr, size, value, ud): code_stores.append((addr, uc.reg_read(UC_X86_REG_CR0), uc.reg_read(UC_X86_REG_EFLAGS)))
h_store = E.mu.hook_add(UC_HOOK_MEM_WRITE, _code_store, begin=CODE_VA, end=CODE_VA + 5)
k = kpoke(CODE_VA, bytes.fromhex('c20400'))
check('K: write into game code -> k reply, status 0, bytes read back', k is not None and k[5:9] == struct.pack('<I', CODE_VA) and k[9] == 0 and k[10:] == bytes.fromhex('c20400'), k and k.hex())
check('K: each of the 3 code stores ran with CR0.WP clear and interrupts off', sorted(a for a, _, _ in code_stores) == [CODE_VA, CODE_VA + 1, CODE_VA + 2]
      and all(not (c & 0x10000) and not (f & 0x200) for _, c, f in code_stores), [(hex(a), hex(c), hex(f)) for a, c, f in code_stores])
check('K: the code bytes changed (c20400 + the stock tail)', E.mem(CODE_VA, 6) == bytes.fromhex('c204008b5424'), E.mem(CODE_VA, 6).hex())
check('K: CR0 (write protect set again) and EFLAGS (IF) restored', E.mu.reg_read(UC_X86_REG_CR0) == cr0_before and (E.mu.reg_read(UC_X86_REG_EFLAGS) & 0x200) == (fl_before & 0x200), (hex(E.mu.reg_read(UC_X86_REG_CR0)), hex(cr0_before)))
k = kpoke(CODE_VA, CODE_STOCK[:3]); check('K: the original bytes back (restore path)', k is not None and k[9] == 0 and E.mem(CODE_VA, 6) == CODE_STOCK)
g0 = E.mem(S['g_slow_pm'], 4)
k = kpoke(S['g_slow_pm'], b'\x01\x02\x03\x04'); check('K: outside the image (the cave) -> status 1, nothing written, no bytes', k is not None and k[9] == 1 and len(k) == 10 and E.mem(S['g_slow_pm'], 4) == g0, k and k.hex())
k = kpoke(0x1F125F, b'\x01\x02'); check('K: straddles the end of the image range -> status 1', k is not None and k[9] == 1)
# status 2: the kernel says the page is not present AND Unicorn has no page there, so any access to it would stop the emulator
mmv_k = E.stubs[0x80030AE0]
E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: 0 if PNP <= a[0] < PNP + 0x1000 else mmv_k[2](a))
try: pnp_save = bytes(E.mu.mem_read(PNP, 0x1000))
except Exception: pnp_save = None
if pnp_save is not None: E.mu.mem_unmap(PNP, 0x1000)
try: E.mu.mem_read(PNP, 1); pnp_gone = False
except Exception: pnp_gone = True
check('K: test page 0x%X is unmapped in the emulator and refused by MmIsAddressValid' % PNP, pnp_gone and E.stubs[0x80030AE0][2]([PNP]) == 0 and E.stubs[0x80030AE0][2]([PNP - 1]) == 1)
k = kpoke(PNP + 0x10, b'\x90\x90'); check('K: page not present (MmIsAddressValid) -> status 2, no access, no bytes', k is not None and k[9] == 2 and len(k) == 10, k and k.hex())
pv = E.mem(PNP - 1, 1)
k = kpoke(PNP - 1, b'\x90\x90'); check('K: starts on a present page, ends on the missing one -> status 2, the present byte untouched', k is not None and k[9] == 2 and len(k) == 10 and E.mem(PNP - 1, 1) == pv, k and k.hex())
if pnp_save is not None: E.mu.mem_map(PNP, 0x1000); E.mu.mem_write(PNP, pnp_save)
E.stubs[0x80030AE0] = mmv_k
k = kpoke(CODE_VA, b'', 0); check('K: length 0 -> status 3', k is not None and k[9] == 3)
k = kpoke(CODE_VA, b'\xCC' * 4, 52); check('K: length beyond the packet / 51 -> status 3, nothing written', k is not None and k[9] == 3 and E.mem(CODE_VA, 6) == CODE_STOCK)
# address + length that wraps around 32 bits, and the boundaries of the allowed range
k = kpoke(0xFFFFFFF0, b'\xAA' * 0x20); check('K: 0xFFFFFFF0 + len 0x20 (wraps to 0x10) -> status 1 "outside the image range", nothing written, no fault', k is not None and k[9] == 1 and len(k) == 10, k and k.hex())
k = kpoke(0xFFFFFFFF, b'\xAA' * 2); check('K: 0xFFFFFFFF + 2 (wraps) -> status 1', k is not None and k[9] == 1 and len(k) == 10)
k = kpoke(0x1F1260, b'\xAA'); check('K: one past the end of the range (0x1F1260, len 1) -> status 1', k is not None and k[9] == 1 and len(k) == 10)
k = kpoke(0x1F1260 - 51 + 1, b'\xAA' * 51); check('K: 51 bytes ending one past the end -> status 1', k is not None and k[9] == 1 and len(k) == 10)
try: last_b = E.mem(0x1F125F, 1)
except Exception: last_b = None
k = kpoke(0x1F125F, last_b if last_b else b'\x00')
check('K: the last valid byte (0x1F125F, len 1) is NOT refused as out of range (status %s)' % (k[9] if k else None), k is not None and k[9] == (0 if last_b else 2) and (not last_b or E.mem(0x1F125F, 1) == last_b), k and k.hex())
k = kpoke(CODE_VA, b'', 0); check('K: length 0 -> status 3 (again, after the wrap cases)', k is not None and k[9] == 3 and len(k) == 10)
k = kpoke(CODE_VA, b'\xCC' * 51, 52); check('K: length 52 -> status 3, nothing written', k is not None and k[9] == 3 and E.mem(CODE_VA, 6) == CODE_STOCK)
w = wpoke(0xFFFFFFF0, b'\xAA' * 0x20); check('W: a wrapping range is not readable: empty reply, no fault', w is not None and len(w) == 9)
n0 = len(sent); inbox.append((b'HTLMM' + struct.pack('<II', 0xFFFFFFF0, 0x20), PC)); frame()
pk = [p for p, _ in sent[n0:] if p[4:5] == b'm']; check('M: a wrapping range -> empty reply, no access', len(pk) == 1 and len(pk[0]) == 9)
k = kpoke(CODE_VA, bytes.fromhex('c20400')); check('K: still works after the refusals (status 0)', k is not None and k[9] == 0)
k = kpoke(CODE_VA, CODE_STOCK[:3]); check('K: restored again', k is not None and k[9] == 0 and E.mem(CODE_VA, 6) == CODE_STOCK)
del code_stores[:]
w = wpoke(CODE_VA, bytes.fromhex('c20400')); check('W into read-only code: refused (empty reply), no store reached the code (it used to fault)', w is not None and len(w) == 9 and E.mem(CODE_VA, 6) == CODE_STOCK and not code_stores, w and w.hex())
E.mu.hook_del(h_store)
ro_stores = []
def _ro_store(uc, access, addr, size, value, ud): ro_stores.append(addr)
def ro_wpoke(a, n):
    """a plain W of n (<= 4) bytes at a, with a write hook on exactly a .. a + 3 for that one request"""
    del ro_stores[:]; h = E.mu.hook_add(UC_HOOK_MEM_WRITE, _ro_store, begin=a, end=a + 3)
    try: return wpoke(a, b'\x5A' * n), list(ro_stores)
    finally: E.mu.hook_del(h)
for lo, hi, nm in ((0x1D6620, 0x1F1250, '.rdata'), (0x3A5FA0, 0x3ACD38, 'DOLBY')):     # read-only data (XBE flags 0x6): a plain W is refused like code
    rs = [ro_wpoke(a, n) for a, n in ((lo, 1), (lo - 1, 2), (hi - 1, 1), ((lo + hi) // 2 & ~3, 4))]
    check('W into %s (0x%X..0x%X, edges and middle): refused (empty reply), no store reached it' % (nm, lo, hi), all(r is not None and len(r) == 9 and not st for r, st in rs), [(r and r.hex(), [hex(a) for a in st]) for r, st in rs])
w = wpoke(0x1D661C, b'\x11\x22\x33\x44'); check('W just below .rdata (0x1D661C, 4 bytes): unchanged behaviour (written, read back)', w is not None and w[9:13] == b'\x11\x22\x33\x44', w and w.hex())
w = wpoke(S['g_slow_pm'], struct.pack('<I', 555)); check('W outside the code: unchanged behaviour (written, read back)', E.r32(S['g_slow_pm']) == 555 and w is not None and w[9:13] == struct.pack('<I', 555))
E.w32(S['g_slow_pm'], 1234)
cmd(6, 0); frame()
check('cmd 6: screenshot request flag', E.mem(S['OCC_telem_shot_req'], 1) == b'\x01')
E.mu.mem_write(S['OCC_telem_shot_req'], b'\0')
cmd(5, 0); frame()
check('cmd 5: reboot request flag (asm -> cold_boot_handler)', E.mem(S['OCC_telem_reboot_req'], 1) == b'\x01')
hits = []
E.stubs[S['cold_boot_handler']] = ('cold_boot_handler', 0, lambda a: hits.append('reboot'))
E.stubs[S['take_screenshot']] = ('take_screenshot', 0, lambda a: hits.append('shot') or hits.append(('where', E.r32(S['OCC_telem_where']))))
E.call(S['telem_file_tick'])
check('telem_file_tick: reboot request -> cold_boot_handler', hits == ['reboot'])
E.mu.mem_write(S['OCC_telem_reboot_req'], b'\0'); E.mu.mem_write(S['OCC_telem_shot_req'], b'\1'); hits.clear()
E.call(S['telem_file_tick'])
check('telem_file_tick: screenshot request -> take_screenshot, cleared', hits[:1] == ['shot'] and E.mem(S['OCC_telem_shot_req'], 1) == b'\0')
check('BUG-025: breadcrumb 6 while take_screenshot runs, 0 after it', ('where', 6) in hits and E.r32(S['OCC_telem_where']) == 0, hits)
del E.stubs[S['cold_boot_handler']]; del E.stubs[S['take_screenshot']]
check('socket handle 0x80E3A000 accepted (only -1 is INVALID_SOCKET)', E.r32(S['OCC_telem_stat'] + 12) == 0)
cmd(3, 0); frame()
check('cmd 3: capture off', E.mem(S['OCC_telem_on'], 1)[0] == 0)
check('capture off with a PC listening: no file flush requested', E.mem(S['OCC_telem_flush_req'], 1)[0] == 0)
ev_off = [r for p, _ in sent if p[4] == 5 for r in [p[16 + 64 * i: 16 + 64 * (i + 1)] for i in range(struct.unpack_from('<H', p, 6)[0])] if r[0] == 3 and r[1] == 2]
_lb = [p for p, _ in sent if p[4] == 5][-1]; check('capture-off event flushed in the final batch (its last record)', len(ev_off) == 1 and _lb[16 + 64 * (struct.unpack_from('<H', _lb, 6)[0] - 1):][:2] == bytes([3, 2]))

open(_OUT + '/telem_stream.bin', 'wb').write(b''.join(p for p, _ in sent if p[4] == 5))   # for tools/telem_parse.py
print('== telem11: network every Present, upload, kexec, map load')
# a fake xboxkrnl export table at 0x80010000 (kx_export walks it): ordinal -> stub
KX = {}
E.w32(0x80010000 + 0x3C, 0x80); E.w32(0x80010000 + 0x80 + 0x78, 0x1000)
E.w32(0x80011000 + 0x10, 1); E.w32(0x80011000 + 0x1C, 0x2000)
def kexport(ord_, name, nargs, fn, addr=None):
    a = addr or (0x80030000 + ord_ * 16); E.w32(0x80012000 + 4 * (ord_ - 1), a - 0x80010000)
    if fn is not False: E.stubs[a] = (name, nargs, fn)
    return a
kfiles = {}; khandles = {}; kpos = {}
kdirs = {'\\??\\D:\\core'}; kopen = {}; kdel = set(); kflags = {}            # task 014: directories, open handles per path, delete-on-close, fault knobs
CORED = '\\??\\D:\\core'
def k_create(a):
    oa = a[2]; nm = E.r32(oa + 4); ln = struct.unpack('<H', E.mem(nm, 2))[0]; path = E.mem(E.r32(nm + 4), ln).decode()
    disp = a[7]; opts = a[8]
    if opts & 1:                                                          # FILE_DIRECTORY_FILE (task 014: d:\core)
        if disp == 1 and path not in kdirs: return 0xC0000034
        kdirs.add(path); h = 0x500 + len(khandles); khandles[h] = path; kpos[h] = 0; E.w32(a[0], h); return 0
    if path.startswith(CORED + '\\') and CORED not in kdirs: return 0xC000003A          # parent folder missing
    if disp == 2 and path in kfiles: return 0xC0000035                    # FILE_CREATE: exists
    if disp == 1 and path not in kfiles: return 0xC0000034                # FILE_OPEN: missing
    if path.startswith(CORED + '\\') and kflags.get('deny_create_core_tmp') and disp == 5: return 0xC0000022
    if a[1] & 0x40010000 and kopen.get(path): return 0xC0000043           # write / delete access while another handle is open (we share read only)
    h = 0x500 + len(khandles); khandles[h] = path; kpos[h] = 0; kopen[path] = kopen.get(path, 0) + 1
    if disp not in (1, 3) or (disp == 3 and path not in kfiles): kfiles[path] = b''
    E.w32(a[0], h); return 0
def k_write(a):
    if kflags.get('fail_write_after') is not None and len(kfiles[khandles[a[0]]]) >= kflags['fail_write_after']: return 0xC000009C
    kfiles[khandles[a[0]]] += E.mem(a[5], a[6]); return 0
def k_read(a):
    kflags['nreads'] = kflags.get('nreads', 0) + 1
    h = a[0]; off = struct.unpack('<Q', E.mem(a[7], 8))[0] if a[7] else kpos[h]
    if kflags.get('fail_read_at') is not None and off >= kflags['fail_read_at'] and kfiles[khandles[h]].startswith(b'SCENE-SRC'): return 0xC000009C
    d = kfiles[khandles[h]][off:off + a[6]]; E.mu.mem_write(a[5], d); E.w32(a[4], 0); E.w32(a[4] + 4, len(d)); kpos[h] = off + len(d)
    return 0 if d else 0xC0000011
def k_qinfo(a):
    E.mu.mem_write(a[2], bytes(a[3])); E.w32(a[2] + 8, len(kfiles[khandles[a[0]]])); return 0
def k_close(a):
    h = a[0]; path = khandles.get(h)
    if path is None or h not in kpos: return 0
    if path in kopen and kopen[path] > 0 and path not in kdirs: kopen[path] -= 1
    if h in kdel: kdel.discard(h); kfiles.pop(path, None)
    kpos.pop(h, None); return 0
def k_flush(a): return kflags.get('flush_status', 0)
def k_setinfo(a):                                                         # NtSetInformationFile: rename (10) / delete-on-close (13)
    h, cls = a[0], a[4]; path = khandles[h]
    if cls == 13:
        if E.mem(a[2], 1)[0]: kdel.add(h)
        return 0
    assert cls == 10 and a[3] == 16, (cls, a[3])                          # Xbox FILE_RENAME_INFORMATION: BOOLEAN @0, HANDLE root @4, OBJECT_STRING EMBEDDED @8 (len, max, buffer) = 16 B
    repl = E.mem(a[2], 1)[0]; root = E.r32(a[2] + 4); ln, mx, bp = struct.unpack('<HHI', E.mem(a[2] + 8, 8)); to = E.mem(bp, ln).decode()
    assert root == 0 and mx == ln + 1 and E.mem(bp + ln, 1) == b'\0', (root, ln, mx)
    ren_log.append((path, to, repl))
    if kflags.get('rename_fail') == 'always': return 0xC0000001
    if kflags.get('rename_fail') == 'collide_then_fail': return 0xC0000035 if repl else 0xC0000001   # replace refused as a collision, and the plain rename fails too
    if to in kfiles:
        if not repl or kflags.get('rename_fail') == 'no_replace': return 0xC0000035   # name collision
        if kopen.get(to): return 0xC0000043
    elif kflags.get('rename_fail') == 'missing_dst': return 0xC0000001
    kfiles[to] = kfiles.pop(path); khandles[h] = to
    kopen[to] = kopen.get(to, 0) + 1; kopen[path] = max(0, kopen.get(path, 1) - 1)
    return 0
ren_log = []
kexport(219, 'NtReadFile', 8, k_read); kexport(211, 'NtQueryInformationFile', 5, k_qinfo)
kexport(190, 'NtCreateFile', 9, k_create); kexport(236, 'NtWriteFile', 8, k_write); kexport(187, 'NtClose', 1, k_close)
kexport(198, 'NtFlushBuffersFile', 2, k_flush); kexport(226, 'NtSetInformationFile', 5, k_setinfo)
E.mu.mem_map(0x81000000, 0x10000)
CONTIG = [0x81000000]; kexport(165, 'MmAllocateContiguousMemory', 1, lambda a: CONTIG[0])
persist = []; kexport(178, 'MmPersistContiguousMemory', 3, lambda a: persist.append(a))
LDP_VAR = kexport(164, 'LaunchDataPage', 0, False, addr=0x80040000); E.w32(LDP_VAR, 0)
IMG = kexport(326, 'XeImageFileName', 0, False, addr=0x80040100)
imgpath = b'\\Device\\Harddisk0\\Partition1\\Games\\Halo 720p\\default.xbe'
E.mu.mem_write(0x80040200, imgpath); E.mu.mem_write(IMG, struct.pack('<HHI', len(imgpath), len(imgpath) + 1, 0x80040200))
p0 = E.r32(S['OCC_telem_presents'])
n0 = len(sent); inbox.append((b'HTLMP', PC)); E.call(S['OCC_telem_net_tick'])
pong = [p for p, _ in sent[n0:] if p[4:5] == b'p']
check('telem_net_tick (every Present) polls: ping answered outside gov_frame', len(pong) == 1 and E.r32(S['OCC_telem_presents']) == p0 + 1)
print('== BUG-025 breadcrumbs (epeek-able) and the deliberate hang (cmd 18)')
check('telem_where 0 after telem_net_tick (back in Halo), set in this Present', E.r32(S['OCC_telem_where']) == 0 and E.r32(S['OCC_telem_where_p']) == p0 + 1)
ri = E.r32(S['OCC_telem_rxlog_i']); inbox.append((b'HTLMM' + struct.pack('<II', S['g_slow_pm'], 4), PC)); inbox.append((b'HTLMZscreenshots\0', PC))
E.call(S['OCC_telem_net_tick']); pr = E.r32(S['OCC_telem_presents'])
rl = [struct.unpack('<2I8s', E.mem(S['OCC_telem_rxlog'] + 16 * ((ri + k) & 7), 16)) for k in range(2)]
check('rxlog: the last datagrams in order (presents, kind | sub << 8 | len << 16, payload 5..12)',
      E.r32(S['OCC_telem_rxlog_i']) == ri + 2 and rl[0] == (pr, ord('M') | (S['g_slow_pm'] & 0xFF) << 8 | 13 << 16, struct.pack('<II', S['g_slow_pm'], 4))
      and rl[1][0] == pr and rl[1][1] & 0xFF == ord('Z') and rl[1][2] == b'screensh', rl)
cmd(18, 0x12345678); E.call(S['OCC_telem_net_tick'])
check('cmd 18 without the HANG magic: ignored', E.mem(S['OCC_telem_hang_req'], 1) == b'\0' and E.r32(S['OCC_telem_where']) == 0)
cmd(18, 0x474E4148); E.call(S['OCC_telem_net_tick'])
check('cmd 18 HANG: armed for the next Present, this one finishes', E.mem(S['OCC_telem_hang_req'], 1) == b'\1' and E.r32(S['OCC_telem_where']) == 0)
sp = 0x50F000 - 4; E.w32(sp, EMU_RET); E.mu.reg_write(UC_X86_REG_ESP, sp); pr = E.r32(S['OCC_telem_presents'])
E.mu.emu_start(S['OCC_telem_net_tick'], EMU_RET, count=20000); eip = E.mu.reg_read(UC_X86_REG_EIP)
check('HANG: the game thread spins in telem_net_tick (20000 instructions, no return), breadcrumb 0xDEAD, presents + 1',
      eip != EMU_RET and E.r32(S['OCC_telem_where']) == 0xDEAD and E.r32(S['OCC_telem_where_p']) == pr + 1 and E.r32(S['OCC_telem_presents']) == pr + 1, hex(eip))
E.mu.mem_write(S['OCC_telem_hang_req'], b'\0')                     # (test only: on the console only a reset / relaunch clears it)
cmd(18, 0x32474E48); E.call(S['OCC_telem_net_tick'])
check("cmd 18 'HNG2' (#184): armed as 2 for the next Present (the HANG plant at IRQL 2), this one finishes", E.mem(S['OCC_telem_hang_req'], 1) == b'\2' and E.r32(S['OCC_telem_where']) == 0)
raised = []; E.stubs[EMU_STUB + 0xE6B8] = ('KfRaiseIrql', 0, lambda a: (raised.append(E.mu.reg_read(UC_X86_REG_ECX)), 0)[1])
def hang_run(req):                                                  # a Present that spins: how many KfRaiseIrql(2) it made first
    del raised[:]; E.mu.mem_write(S['OCC_telem_hang_req'], bytes([req])); sp = 0x50F000 - 4; E.w32(sp, EMU_RET); E.mu.reg_write(UC_X86_REG_ESP, sp)
    E.mu.emu_start(S['OCC_telem_net_tick'], EMU_RET, count=20000); return E.mu.reg_read(UC_X86_REG_EIP), len(raised), raised[-1:]
e1, n1, _ = hang_run(1); e2, n2, last = hang_run(2)
check("HNG2: the game thread raises to IRQL 2 (DISPATCH_LEVEL) once more than HANG does, then spins in telem_net_tick (no return), breadcrumb 0xDEAD", e1 != EMU_RET and e2 != EMU_RET and n2 == n1 + 1 and last == [2] and E.r32(S['OCC_telem_where']) == 0xDEAD, (n1, n2, last))
E.mu.mem_write(S['OCC_telem_hang_req'], b'\0'); E.stubs[EMU_STUB + 0xE6B8] = ('KfRaiseIrql', 0, lambda a: 0)
if pong:
    pg = pong[0]
    check('pong v11: map name / type / net state / build tag', len(pg) >= 105 and pg[61:85].rstrip(b'\0') == BUILD_TAG and struct.unpack_from('<H', pg, 59)[0] == 3, pg[61:85].rstrip(b'\0'))
import zlib
blob = bytes((i * 7 + 3) & 255 for i in range(5000))
def up(payload):
    n1 = len(sent); inbox.append((b'HTLMU' + payload, PC)); E.call(S['OCC_telem_net_tick'])
    r = [p for p, _ in sent[n1:] if p[4:5] == b'u']
    return struct.unpack_from('<BxxII', r[-1], 5) if r else None   # (op, status, value)
r = up(b'O' + struct.pack('<II', len(blob), zlib.crc32(blob)) + b'dev.xbe\0')
check('upload open -> \\??\\D:\\dev.xbe, ok', r and r[0] == ord('O') and r[1] == 0 and '\\??\\D:\\dev.xbe' in kfiles, r)
r = up(b'D' + struct.pack('<I', 0) + blob[:1024]); check('chunk 0 acked, next 1024', r == (ord('D'), 0, 1024), r)
r = up(b'D' + struct.pack('<I', 2048) + blob[2048:3072]); check('out-of-order chunk refused: status 2, next 1024', r == (ord('D'), 2, 1024), r)
r = up(b'D' + struct.pack('<I', 0) + blob[:1024]); check('duplicate chunk refused, next still 1024', r == (ord('D'), 2, 1024), r)
for off in range(1024, len(blob), 1024): r = up(b'D' + struct.pack('<I', off) + blob[off:off + 1024])
check('all chunks acked', r == (ord('D'), 0, len(blob)), r)
r = up(b'C'); check('close: size + CRC ok, file == data', r == (ord('C'), 0, zlib.crc32(blob)) and kfiles['\\??\\D:\\dev.xbe'] == blob, r)
r = up(b'O' + struct.pack('<II', 4, 0) + b'..\\boot.ini\0'); check('bad name refused (status 7)', r and r[1] == 7, r)
r = up(b'O' + struct.pack('<II', 4, 12345) + b'x.bin\0'); up(b'D' + struct.pack('<I', 0) + b'abcd'); r = up(b'C')
check('CRC mismatch -> status 3', r and r[1] == 3, r)
r = up(b'D' + struct.pack('<I', 0) + b'x'); check('data with no open transfer -> status 5', r and r[1] == 5, r)

print('== task 014: scene fixtures (PC F: copy between d:\\core\\core.bin and D:\\scene_<name>.bin)')
import random
CORE_N = 0x345000; CF = '\\??\\D:\\core\\core.bin'; CT = '\\??\\D:\\core\\core.tmp'
def scene_p(n): return '\\??\\D:\\scene_%s.bin' % n
rng = random.Random(14); BLOB_A = rng.randbytes(CORE_N); BLOB_B = rng.randbytes(CORE_N)
def scn(mode, name):
    n1 = len(sent); inbox.append((b'HTLMF' + mode + name + b'\0', PC)); E.call(S['OCC_telem_net_tick'])
    r = [p for p, _ in sent[n1:] if p[4:5] == b'f']
    return struct.unpack_from('<BBxII', r[-1], 5) if r else None            # (mode, via, status, value)
def snap(): return dict(kfiles)
def untouched(before, but=()): return all(kfiles.get(k) == v for k, v in before.items() if k not in but) and set(kfiles) - set(before) == set()
def stray(): return sorted(k for k in kfiles if k.endswith('.tmp'))
kfiles[CF] = BLOB_A
r = scn(b'S', b'b30_battle')
check('F S: core slot -> D:\\scene_b30_battle.bin, status 0, value 0x345000, via 0', r == (ord('S'), 0, 0, CORE_N) and kfiles.get(scene_p('b30_battle')) == BLOB_A, r)
check('... core slot untouched, no temp file left', kfiles[CF] == BLOB_A and not stray(), stray())
check('... renamed with ReplaceIfExists from a temp next to the scene', ren_log[-1] == ('\\??\\D:\\scene_b30_battle.tmp', scene_p('b30_battle'), 1), ren_log[-1])
kfiles[scene_p('other')] = BLOB_B
r = scn(b'L', b'other')
check('F L: scene -> core slot, status 0, core == scene, scene untouched, no temp', r == (ord('L'), 0, 0, CORE_N) and kfiles[CF] == BLOB_B and kfiles[scene_p('other')] == BLOB_B and not stray(), r)
check('... via a temp in d:\\core, ReplaceIfExists', ren_log[-1] == (CT, CF, 1), ren_log[-1])
# size refusals: the real core slot is never touched
for what, blob, want in (('1 byte short', BLOB_A[:-1], CORE_N - 1), ('1 byte long', BLOB_A + b'\0', CORE_N + 1), ('empty', b'', 0), ('first chunk only', BLOB_A[:0x10000], 0x10000)):
    kfiles[scene_p('bad')] = blob; b = snap(); r = scn(b'L', b'bad')
    check('F L with a source %s: status 4, value = bytes seen, core slot untouched, temp deleted' % what, r and r[2] == 4 and r[3] == want and untouched(b) and not stray(), r)
kfiles[CF] = BLOB_A[:5]; b = snap(); r = scn(b'S', b'tiny')
check('F S with a short core slot: status 4, no scene_tiny.bin, no temp', r and r[2] == 4 and scene_p('tiny') not in kfiles and not stray(), r)
kfiles[scene_p('huge')] = BLOB_A + bytes(0x40000); b = snap(); kflags['nreads'] = 0; r = scn(b'L', b'huge')
check('F L with a source 256 KB too long: refused after ~0x345000 B, not read to the end', r and r[2] == 4 and kflags['nreads'] <= 54 and untouched(b) and not stray(), (r, kflags['nreads']))
kfiles[CF] = BLOB_A
b = snap(); r = scn(b'L', b'nosuch')
check('F L with a missing scene: status 3, value STATUS_OBJECT_NAME_NOT_FOUND, nothing touched', r and r[2] == 3 and r[3] == 0xC0000034 and untouched(b), r)
# bad requests (status 1) change nothing
b = snap(); bad = [scn(b'X', b'ok'), scn(b'L', b''), scn(b'L', b'a b'), scn(b'L', b'..\\x'), scn(b'L', b'a.bin'), scn(b'S', b'x' * 33), scn(b'L', b'a/b')]
check('bad mode / empty / space / backslash / dot / 33 chars / slash: status 1 each, nothing touched', all(x and x[2] == 1 for x in bad) and untouched(b), bad)
# task 093: F G <name> = the deploy promote step: D:\<name> renamed over D:\good.xbe (the boot guard's fallback), no copy
GX = '\\??\\D:\\good.xbe'; DX = '\\??\\D:\\dev.xbe'
kfiles[DX] = b'OLD-DEV'; kfiles[GX] = b'OLDER'; r = scn(b'G', b'dev.xbe')
check('F G dev.xbe: status 0, good.xbe = the old dev.xbe, dev.xbe gone, ReplaceIfExists', r and r[0] == ord('G') and r[2] == 0 and kfiles.get(GX) == b'OLD-DEV' and DX not in kfiles
      and ren_log[-1] == (DX, GX, 1), (r, ren_log[-1:]))
b = snap(); r = scn(b'G', b'dev.xbe')
check('F G with no dev.xbe (first deploy): status 3, value 0xC0000034, good.xbe kept', r and r[2] == 3 and r[3] == 0xC0000034 and untouched(b), r)
kfiles[DX] = b'NEW'; kflags['rename_fail'] = 'no_replace'; r = scn(b'G', b'dev.xbe'); kflags.pop('rename_fail')
check('F G when the kernel refuses the replace: delete + rename (via 1), status 0', r and r[1] == 1 and r[2] == 0 and kfiles.get(GX) == b'NEW', r)
b = snap(); bad = [scn(b'G', b'a\\b'), scn(b'S', b'a.bin')]
check('F G keeps the name rules (no backslash); a dot is only allowed for G', all(x and x[2] == 1 for x in bad) and untouched(b), bad)
check('the watchdog hold is balanced after every F (hg_hold 0)', E.r32(S['OCC_hg_hold']) == 0, E.r32(S['OCC_hg_hold']))
kfiles.pop(GX, None)
b = snap(); kfiles[scene_p('x' * 32)] = BLOB_B; r = scn(b'L', b'x' * 32); kfiles[CF] = BLOB_A; kfiles.pop(scene_p('x' * 32))
check('a 32-char name is fine', r and r[2] == 0, r)
# refused requests must not disturb an upload in progress (its buffered bytes stay)
up(b'O' + struct.pack('<II', 4, zlib.crc32(b'abcd')) + b'keep.bin\0'); up(b'D' + struct.pack('<I', 0) + b'ab'); rb = scn(b'L', b'a b'); up(b'D' + struct.pack('<I', 2) + b'cd'); rc_ = up(b'C')
check('a refused F (status 1) mid-upload leaves the upload intact: CRC ok, file == abcd', rb and rb[2] == 1 and rc_ and rc_[1] == 0 and kfiles.get('\\??\\D:\\keep.bin') == b'abcd', (rb, rc_)); kfiles.pop('\\??\\D:\\keep.bin', None)
# busy: a core request byte pending, an upload open
for addr, nm in ((0x2E36B5, 'core_save'), (0x2E36B6, 'core_load')):
    E.mu.mem_write(addr, b'\1'); b = snap(); r = scn(b'L', b'other'); E.mu.mem_write(addr, b'\0')
    check('F L while %s is pending: status 2, nothing touched' % nm, r and r[2] == 2 and untouched(b), r)
kfiles[CF] = BLOB_A; kfiles[scene_p('other')] = BLOB_B
up(b'O' + struct.pack('<II', 4, 0) + b'busy.bin\0'); up(b'D' + struct.pack('<I', 0) + b'ab'); r = scn(b'L', b'other'); r2 = up(b'D' + struct.pack('<I', 2) + b'cd')
check('F L while an upload was left open (dead PC): that upload is closed, the copy runs, status 0, core == scene', r and r[2] == 0 and kfiles[CF] == BLOB_B and not stray(), r)
check('... and the abandoned upload is gone (a data packet now: status 5, no transfer)', r2 and r2[1] == 5, r2)
kfiles.pop('\\??\\D:\\busy.bin', None); kfiles[CF] = BLOB_A
# the kernel refuses to replace: delete the old file, rename without replace (via = 1); the data lands, no temp
kfiles[CF] = BLOB_A; kfiles[scene_p('other')] = BLOB_B; kflags['rename_fail'] = 'no_replace'
r = scn(b'L', b'other')
check('rename refuses replace: fallback delete + rename, status 0, via 1, core == scene, no temp', r == (ord('L'), 1, 0, CORE_N) and kfiles[CF] == BLOB_B and not stray(), r)
check('... the fallback renamed WITHOUT replace', ren_log[-1] == (CT, CF, 0) and ren_log[-2] == (CT, CF, 1), ren_log[-2:])
kfiles[scene_p('keepme')] = BLOB_A; kfiles[CF] = BLOB_B
r = scn(b'S', b'keepme')
check('F S over an existing scene with the same fallback: via 1, new data, no temp', r == (ord('S'), 1, 0, CORE_N) and kfiles[scene_p('keepme')] == BLOB_B and not stray(), r)
# every rename fails: the destination is gone (via 1) but the temp file is KEPT as the only complete copy
kflags['rename_fail'] = 'always'; kfiles[CF] = BLOB_A; kfiles[scene_p('keepme')] = BLOB_B; b = snap(); nr = len(ren_log); r = scn(b'S', b'keepme')
check('rename fails with a NON-collision error: status 7, via 0, destination NOT deleted, temp deleted (no fallback)', r == (ord('S'), 0, 7, 0xC0000001) and untouched(b) and not stray(), r)
check('... (only one rename attempt, with replace)', [x[2] for x in ren_log[nr:]] == [1], ren_log[nr:])
kflags['rename_fail'] = 'collide_then_fail'; kfiles[CF] = BLOB_A; kfiles[scene_p('keepme')] = BLOB_B
r = scn(b'S', b'keepme')
check('collision, then the plain rename fails too: status 7, via 1, value = the 2nd NTSTATUS, temp KEPT with the full data', r == (ord('S'), 1, 7, 0xC0000001) and kfiles.get('\\??\\D:\\scene_keepme.tmp') == BLOB_A and scene_p('keepme') not in kfiles, r)
kfiles.pop('\\??\\D:\\scene_keepme.tmp', None)
# the destination does not exist and the rename fails: nothing was deleted, so the temp is deleted too
kflags['rename_fail'] = 'always'; kfiles[CF] = BLOB_A; b = snap(); r = scn(b'S', b'fresh')
check('rename fails, no old destination: status 7, via 0, temp deleted, nothing else touched', r and r[1:3] == (0, 7) and untouched(b) and not stray(), r)
kflags.pop('rename_fail')
# temp cannot be created / write fails / flush fails: destination untouched, nothing left behind
kflags['deny_create_core_tmp'] = 1; kfiles[CF] = BLOB_A; kfiles[scene_p('other')] = BLOB_B; b = snap(); r = scn(b'L', b'other'); kflags.pop('deny_create_core_tmp')
check('temp create denied: status 5, core slot untouched', r and r[2] == 5 and r[3] == 0xC0000022 and untouched(b), r)
kflags['fail_write_after'] = 0x80000; b = snap(); r = scn(b'L', b'other'); kflags.pop('fail_write_after')
check('write error mid-copy: status 6, core slot untouched, temp deleted', r and r[2] == 6 and untouched(b) and not stray(), r)
kflags['flush_status'] = 0xC0000185; b = snap(); r = scn(b'L', b'other'); kflags.pop('flush_status')
check('flush error: status 6, core slot untouched, temp deleted', r and r[2] == 6 and untouched(b) and not stray(), r)
kfiles[scene_p('rd')] = b'SCENE-SRC' + BLOB_B[9:]; kflags['fail_read_at'] = 0x20000; b = snap(); r = scn(b'L', b'rd'); kflags.pop('fail_read_at')
check('read error mid-copy: status 6, core slot untouched, temp deleted', r and r[2] == 6 and untouched(b) and not stray(), r)
# d:\core missing (never saved on this console): created, like Halo's own core_save does
kdirs.discard(CORED); kfiles.pop(CF, None); r = scn(b'L', b'other')
check('d:\\core missing: created, status 0, core.bin == scene', r and r[2] == 0 and CORED in kdirs and kfiles[CF] == BLOB_B, r)
# tl_get keeps its last file open (share read): the copy must close it first or the replace / delete of that file is refused
inbox.append((b'HTLMG' + struct.pack('<I', 0) + b'scene_keepme.bin\0', PC)); kfiles[scene_p('keepme')] = BLOB_A; E.call(S['OCC_telem_net_tick'])
check('(setup) a mid-file get chunk of scene_keepme.bin keeps the read handle open', kopen.get(scene_p('keepme'), 0) == 1, kopen.get(scene_p('keepme')))
inbox.append((b'HTLMG' + struct.pack('<I', CORE_N - 100) + b'scene_keepme.bin\0', PC)); E.call(S['OCC_telem_net_tick'])
check('the LAST (short) get chunk closes the handle: nothing holds the file after a download (Halo core_save can write it)', kopen.get(scene_p('keepme'), 0) == 0, kopen.get(scene_p('keepme')))
inbox.append((b'HTLMG' + struct.pack('<I', CORE_N - 100) + b'scene_keepme.bin\0', PC)); n1 = len(sent); E.call(S['OCC_telem_net_tick'])
g = [p for p, _ in sent[n1:] if p[4:5] == b'g']
check('... a resent last chunk reopens, answers, closes again', g and len(g[0]) - 17 == 100 and kopen.get(scene_p('keepme'), 0) == 0, g and len(g[0]) - 17)
inbox.append((b'HTLMG' + struct.pack('<I', 0) + b'scene_keepme.bin\0', PC)); E.call(S['OCC_telem_net_tick'])
kfiles[CF] = BLOB_B; r = scn(b'S', b'keepme')
check("F S over the file a get still holds open: the get handle is closed first, status 0, new data", r and r[2] == 0 and kfiles[scene_p('keepme')] == BLOB_B and kopen.get(scene_p('keepme'), 0) == 0, r)
inbox.append((b'HTLMG' + struct.pack('<I', 0) + b'scene_keepme.bin\0', PC)); n1 = len(sent); E.call(S['OCC_telem_net_tick'])
g = [p for p, _ in sent[n1:] if p[4:5] == b'g']
check('... and a later get reopens the file and reads the new data', g and g[0][17:17 + 16] == BLOB_B[:16], g and g[0][17:33])
for k in [k for k in kfiles if 'scene_' in k or k.endswith('.tmp')]: kfiles.pop(k)
kfiles.pop(CF, None)
# HalReturnToFirmware: a fake routine; install_cold_boot_handler traps it and keeps the original bytes
HRTF = 0x80050000; E.mu.mem_write(HRTF, bytes.fromhex('558bec8b4508')); E.w32(S['ptr_HalReturnToFirmware'], HRTF)
E.call(S['install_cold_boot_handler']); E.call(S['install_cold_boot_handler'])
check('cold-boot trap installed, original 6 bytes kept (also after a 2nd install)', E.mem(HRTF, 1) == b'\x68' and E.mem(S['g_hrtf_orig'], 6) == bytes.fromhex('558bec8b4508'))
inbox.append((b'HTLMXdev.xbe\0', PC)); E.call(S['OCC_telem_net_tick'])
ldp = E.r32(LDP_VAR)
lp = E.mem(ldp + 8, 520).split(b'\0')[0] if ldp else b''
check('X dev.xbe -> LaunchDataPage {0xFFFFFFFF, 0, "<dir>;dev.xbe"}, persistent, request set',
      ldp == 0x81000000 and E.r32(ldp) == 0xFFFFFFFF and E.r32(ldp + 4) == 0 and lp == b'\\Device\\Harddisk0\\Partition1\\Games\\Halo 720p;dev.xbe'
      and persist and persist[0][2] == 1 and E.mem(S['OCC_telem_launch_req'], 1) == b'\x01', lp)
hr = []; E.stubs[HRTF] = ('HalReturnToFirmware', 1, lambda a: hr.append(a[0]))
E.stubs[S['cold_boot_handler']] = ('cold_boot_handler', 0, lambda a: hr.append('cold'))   # (HalReturnToFirmware never returns on HW)
E.call(S['telem_file_tick'])
check('telem_file_tick: HalReturnToFirmware restored and called with 2 (quick reboot)', hr[:1] == [2] and E.mem(HRTF, 6) == bytes.fromhex('558bec8b4508'), hr)
del E.stubs[HRTF]; del E.stubs[S['cold_boot_handler']]; E.mu.mem_write(S['OCC_telem_launch_req'], b'\0')
if 'OCC_telem_relaunch_arm' in S:
    print('== telem21 survivability: relaunch ourselves after a crash / from the DPC')
    def rc(fn, args=()): E.call(fn, args=args); return E.mu.reg_read(UC_X86_REG_EAX)
    CONTIG[0] = 0x81002000; E.w32(LDP_VAR, 0)
    E.w32(S['OCC_telem_presents'], 299); E.call(S['OCC_telem_net_tick'])
    pg = E.mem(0x81002000 + 8, 520).split(b'\0')[0]
    check('self launch page prepared at 300 Presents: "<dir>;default.xbe" (the running image), kernel pointer untouched',
          pg == b'\\Device\\Harddisk0\\Partition1\\Games\\Halo 720p;default.xbe' and E.r32(LDP_VAR) == 0, pg)
    E.w32(S['OCC_telem_presents'], 500)
    check('no relaunch within 1200 Presents of boot (no reboot loop)', rc(S['OCC_telem_relaunch_arm']) == 0 and E.r32(LDP_VAR) == 0)
    E.w32(S['OCC_telem_presents'], 5000)
    check('armed later: LaunchDataPage -> the prepared page', rc(S['OCC_telem_relaunch_arm']) == 1 and E.r32(LDP_VAR) == 0x81002000)
    check('telem_boot stored telem_kexec for the C side', E.r32(S['OCC_telem_kexec_addr']) == S['telem_kexec'])
    E.w32(LDP_VAR, 0); cmd(15, 0); E.call(S['OCC_telem_net_tick'])
    check('cmd 15 0: auto-recover off -> not armed', rc(S['OCC_telem_relaunch_arm']) == 0 and E.r32(LDP_VAR) == 0)
    hr = []; E.stubs[S['telem_kexec']] = ('telem_kexec', 0, lambda a: hr.append('kexec'))
    E.mu.mem_write(0x2FF0000, b'HTLMEX'); E.call(S['OCC_telem_dpc_cmd'], args=(0x2FF0000, 6))
    check('DPC E X: relaunch forced (even with auto-recover off) -> telem_kexec', hr == ['kexec'] and E.r32(LDP_VAR) == 0x81002000, hr)
    check('... auto-recover setting restored after', E.mem(S['OCC_telem_autorecover'], 1) == b'\0')
    cmd(15, 1); E.call(S['OCC_telem_net_tick']); del E.stubs[S['telem_kexec']]; E.w32(LDP_VAR, 0)
if 'OCC_telem_mbench' in S:
    print('== gov9: memory read benchmark (cmd 17)')
    cmd(17, 0x200000); E.call(S['OCC_telem_net_tick']); E.call(S['OCC_telem_net_tick'])   # (runs on the Present after)
    mb = [E.r32(S['OCC_telem_mbench'] + 4 * i) for i in range(5)]
    check('cmd 17 VA: 72 KB read 3x (cold / again / prefetched next 72 KB), run counted, VA cleared',
          mb[3] == 73728 and mb[4] == 1 and E.r32(S['OCC_telem_mbench_va']) == 0, mb)
    cmd(17, 0x445000); E.call(S['OCC_telem_net_tick']); E.call(S['OCC_telem_net_tick'])
    check('... an unreadable region -> not read (bytes = ~0)', E.r32(S['OCC_telem_mbench'] + 12) == 0xFFFFFFFF and E.r32(S['OCC_telem_mbench'] + 16) == 1)
if 'OCC_prof_isr' in S:
    print('== gov10 sampling profiler: IDT clock-vector hook')
    IDT = 0x6E0000; E.mu.mem_write(IDT, bytes(0x800))
    E.mu.reg_write(UC_X86_REG_IDTR, (0, IDT, 0x7FF, 0))
    ORIG = 0x80012340
    E.mu.mem_write(IDT + 0x30 * 8, struct.pack('<HHHH', ORIG & 0xFFFF, 8, 0x8E00, ORIG >> 16))
    E.mu.mem_write(ORIG, b'\xC3')                               # (the 'original ISR' = ret, for the test)
    E.mu.mem_map(0xC0000000, 0x2000); E.mu.mem_map(0xC0300000, 0x1000)   # PTE / PDE self-map (all not present)
    E.w32(S['OCC_prof_req'], 3); E.call(S['OCC_telem_net_tick'])
    check('probe (req 3): IDT base / handler / gate read, nothing written', E.r32(S['OCC_prof_idt']) == IDT and E.r32(S['OCC_prof_orig']) == ORIG and E.r32(S['OCC_prof_gate']) == 0x8E00 and E.r32(S['OCC_prof_installed']) == 0)
    E.w32(S['OCC_prof_req'], 1); E.call(S['OCC_telem_net_tick'])
    lo, sel, gate, hi = struct.unpack('<HHHH', E.mem(IDT + 0x30 * 8, 8))
    check('install (req 1): clock vector -> prof_isr, selector / gate kept, ring allocated', (hi << 16 | lo) == S['OCC_prof_isr'] and sel == 8 and gate == 0x8E00 and E.r32(S['OCC_prof_installed']) == 1 and E.r32(S['OCC_prof_buf']) != 0)
    buf = E.r32(S['OCC_prof_buf']); E.w32(S['OCC_prof_on'], 1); i0 = E.r32(S['OCC_prof_idx'])
    sp0 = E.mu.reg_read(UC_X86_REG_ESP)
    E.call(S['OCC_prof_isr'])
    ret_at = E.r32(buf + (4 << E.r32(S['OCC_prof_sh'])) * (i0 & E.r32(S['OCC_prof_mask'])) if 'OCC_prof_sh' in S else buf + 4 * (i0 & 0xFFFF))
    check('prof_isr: interrupted EIP stored in the ring, index + tick counted, jumps to the original ISR (stack balanced)', E.r32(S['OCC_prof_idx']) == i0 + 1 and E.r32(S['OCC_prof_ticks']) >= 1 and ret_at != 0 and E.mu.reg_read(UC_X86_REG_ESP) == sp0, hex(ret_at))
    E.w32(S['OCC_prof_on'], 0); E.call(S['OCC_prof_isr'])
    check('... prof_on 0: ticks only, no sample', E.r32(S['OCC_prof_idx']) == i0 + 1)
    if 'OCC_prof_sh' in S:
        print('  -- telem57 stack scan (records of 1 << prof_sh dwords)')
        sh = E.r32(S['OCC_prof_sh']); RW = 1 << sh
        E.w32(0xC0300000 + (0x6D1000 >> 22) * 4, 0x1003)             # PDE present (4 KB pages)
        STK = 0x6D0FC0                                                # ISR entry ESP; interrupted stack at +12
        vals = [0x500000, 0x0BB0DF, 0x12345, 0x0BB0DA, 0x0BB0DF, 0x3B5000 + 0x100, 0x7FFFFFFF, 0x0BB0DF, 0x0BB0DF, 0x0BB0DF, 0x0BB0DF, 0x0BB0DF, 0x0BB0DF]
        nb = (0x6D1000 - (STK + 12)) // 4
        def isr_at(sp, words):
            E.w32(sp, EMU_RET); E.w32(sp + 4, 8); E.w32(sp + 8, 0x202)
            for k, v in enumerate(words): E.w32(sp + 12 + 4 * k, v)
            E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.emu_start(S['OCC_prof_isr'], EMU_RET, count=200000)
            return E.mu.reg_read(UC_X86_REG_ESP) == sp + 4
        def is_cand(v):
            if not (0x11006 <= v < 0x1D6620 or 0x3B5006 <= v < E.r32(S['OCC_prof_hi'])): return False
            b = E.mem(v - 6, 6)
            return b[1] == 0xE8 or (b[4] == 0xFF and b[5] & 0x38 == 0x10) or (b[3] == 0xFF and b[4] & 0x38 == 0x10) or (b[0] == 0xFF and b[1] & 0x38 == 0x10)
        E.w32(0xC0000000 + (0x6D1000 >> 12) * 4, 0)                   # next page NOT present
        E.w32(S['OCC_prof_on'], 1); i0 = E.r32(S['OCC_prof_idx']); m = E.r32(S['OCC_prof_mask'])
        ok = isr_at(STK, vals[:nb] + [0x0BB0DF] * 4)                   # (words past the page are written but must not be read)
        rec = struct.unpack('<%dI' % RW, E.mem(buf + 4 * RW * (i0 & m), 4 * RW))
        exp = [v for v in vals[:nb] if is_cand(v)][:RW - 1]
        check('stack scan: EIP + call-site return addresses, junk / out-of-range skipped, stops at an unmapped page', ok and rec[0] == EMU_RET and list(rec[1:1 + len(exp)]) == exp and not any(rec[1 + len(exp):]) and E.r32(S['OCC_prof_idx']) == i0 + 1, (rec[:8], exp))
        E.w32(0xC0000000 + (0x6D1000 >> 12) * 4, 0x6D1003)            # next page present -> scan continues
        ok = isr_at(STK, vals[:nb] + [0x0BB0DF] * 40)
        rec = struct.unpack('<%dI' % RW, E.mem(buf + 4 * RW * ((i0 + 1) & m), 4 * RW))
        exp = ([v for v in vals[:nb] if is_cand(v)] + [0x0BB0DF] * 40)[:RW - 1]
        check('... page present: the scan crosses it, the record fills up (%d slots)' % (RW - 1), ok and list(rec[1:]) == exp, rec[:4])
        E.w32(S['OCC_prof_div'], 3); i1 = E.r32(S['OCC_prof_idx'])
        for _ in range(6): isr_at(STK, vals[:nb])
        check('prof_div 3: every 3rd tick sampled', E.r32(S['OCC_prof_idx']) == i1 + 2)
        E.w32(S['OCC_prof_div'], 1); E.w32(S['OCC_prof_on'], 0)
    E.w32(S['OCC_prof_req'], 2); E.call(S['OCC_telem_net_tick'])
    lo, sel, gate, hi = struct.unpack('<HHHH', E.mem(IDT + 0x30 * 8, 8))
    check('uninstall (req 2): the original handler back', (hi << 16 | lo) == ORIG and E.r32(S['OCC_prof_installed']) == 0)
    E.mu.mem_write(IDT + 0x30 * 8, struct.pack('<HHHH', 0x1234, 8, 0x8E00, 0x0040))   # handler outside the kernel
    E.w32(S['OCC_prof_req'], 1); E.call(S['OCC_telem_net_tick'])
    check('a handler outside the kernel range -> refused (prof_err 1)', E.r32(S['OCC_prof_err']) == 1 and E.r32(S['OCC_prof_installed']) == 0)
mp = []; E.stubs[0x0BBDC0] = ('map_name', 0, lambda a: mp.append(E.mem(E.mu.reg_read(UC_X86_REG_EAX), 20).split(b'\0')[0]))
inbox.append((b'HTLMLlevels\\b30\\b30\0', PC)); E.call(S['telem_file_tick'])
check('L levels\\b30\\b30 -> map_name(EAX = name) on the next Present', mp == [b'levels\\b30\\b30'], mp)
del E.stubs[0x0BBDC0]

print('== telem12: input record / playback (controller 1), file play, G get')
G = 0x6F0000; E.w32(0x2F8CA0, G)
XS = 0x6F1000
def xstate(btn=0, lx=0): return struct.pack('<IH8sHHHH', 0, btn, bytes(8), lx & 0xFFFF, 0, 0, 0)
def tick(t): E.w32(G + 0xC, t)
def inp(btn=0, lx=0):
    E.mu.mem_write(XS, xstate(btn, lx)); E.call(S['OCC_telem_input'], args=(XS, 0))
    st = E.mem(XS, 22); return struct.unpack_from('<H', st, 4)[0], struct.unpack_from('<h', st, 14)[0]
E.mu.mem_write(S['OCC_telem_rec_on'], b'\1')
for t in range(100, 110):
    tick(t)
    for sub in range(2): inp(0x20 | 0x1000 if t == 100 else 0x1000, t * 10 + sub)   # BACK held on the first tick
E.mu.mem_write(S['OCC_telem_rec_on'], b'\0'); tick(110); inp()
recf = kfiles.get('\\??\\D:\\rec0000.inp', b'')
hdr = struct.unpack_from('<6I', recf, 0) if len(recf) >= 64 else (0,) * 6
check('rec off (symbol OCC_telem_rec_on) -> D:\\rec0000.inp: HREC header, 20 samples, start tick 100', hdr[0] == 0x43455248 and hdr[2] == 20 and hdr[4] == 100 and len(recf) == 64 + 20 * 24, hdr)
smp = [struct.unpack_from('<IH18s', recf, 64 + 24 * i) for i in range(hdr[2])]
check('samples: relative tick, n-th call in the tick, BACK masked out', smp and smp[0][:2] == (0, 0) and smp[1][:2] == (0, 1) and smp[19][:2] == (9, 1)
      and struct.unpack_from('<H', smp[0][2], 0)[0] == 0x1000 and struct.unpack_from('<h', smp[3][2], 10)[0] == 1011)
E.mu.mem_write(S['OCC_telem_play_on'], b'\1'); tick(500)
out = []
for t in range(500, 512):
    tick(t)
    for sub in range(3): out.append(inp(0, 0))                        # 3 frames per tick on playback (faster box)
check('playback follows game ticks: tick 500+k -> recorded tick k, sub clamps to the last sample', [o[1] for o in out[:6]] == [1000, 1001, 1001, 1010, 1011, 1011], [o[1] for o in out[:6]])
check('playback ends after the last recorded tick (play_on cleared)', E.mem(S['OCC_telem_play_on'], 1) == b'\0' and out[-1][1] == 0, out[-4:])
E.mu.mem_write(S['OCC_telem_play_on'], b'\1'); tick(600); r = inp(0x20 | 0x8, 0)
check('live BACK + d-pad pass through during playback (the hotkeys stay usable)', r[0] & 0x28 == 0x28 and r[0] & 0x1000, hex(r[0]))
E.mu.mem_write(S['OCC_telem_play_on'], b'\0'); tick(601); inp()
tick(700); inbox.append((b'HTLMYrec0000.inp\0', PC)); E.call(S['OCC_telem_net_tick'])   # playback starts at the current tick
tick(700); r1 = inp(); tick(705); r2 = inp()
check("PC 'Y rec0000.inp' plays the file (loaded from D:)", E.r32(S['OCC_telem_play_n']) == 20 and r1[1] == 1000 and r2[1] == 1050, (E.r32(S['OCC_telem_play_n']), r1, r2))
E.mu.mem_write(S['OCC_telem_play_on'], b'\0'); inp()
n1 = len(sent); inbox.append((b'HTLMG' + struct.pack('<I', 64) + b'rec0000.inp\0', PC)); E.call(S['OCC_telem_net_tick'])
g = [p for p, _ in sent[n1:] if p[4:5] == b'g']
check("G offset 64 rec0000.inp -> 'g' offset, size, data", g and struct.unpack_from('<IIi', g[0], 5) == (64, len(recf), 0) and g[0][17:] == recf[64:64 + 1024], g and struct.unpack_from('<IIi', g[0], 5))
cmd(8, 1); E.call(S['OCC_telem_net_tick']); tick(800); inp(0, 5); cmd(8, 0); E.call(S['OCC_telem_net_tick'])
check('PC cmd 8 records -> rec0001.inp', '\\??\\D:\\rec0001.inp' in kfiles)
# the asm wrapper on input_update's XInputGetState call
xin_calls = []
def xget(a): xin_calls.append(a[0]); E.mu.mem_write(a[1], xstate(0, 4321)); return 0
E.stubs[0x1D138D] = ('XInputGetState', 2, xget)
check('input_update CALL @0xE3991 -> tl_xin', E.r32(0xE3992) == (S['tl_xin'] - 0xE3996) & 0xffffffff)
E.mu.mem_write(S['OCC_telem_play_file'], b'rec0000.inp\0'); E.mu.mem_write(S['OCC_telem_play_req'], b'\1'); tick(900)
E.mu.reg_write(UC_X86_REG_EBP, 0x276A4C); E.call(S['tl_xin'], args=(0x1234, XS))
v0 = struct.unpack_from('<h', E.mem(XS, 22), 14)[0]
E.mu.reg_write(UC_X86_REG_EBP, 0x276A50); E.call(S['tl_xin'], args=(0x1235, XS))
v1 = struct.unpack_from('<h', E.mem(XS, 22), 14)[0]
check('tl_xin: real read, then port 0 gets playback; port 1 untouched (idle mailbox)', xin_calls == [0x1234, 0x1235] and v0 == 1000 and v1 == 4321, (v0, v1))
del E.stubs[0x1D138D]; E.mu.mem_write(S['OCC_telem_play_on'], b'\0'); E.w32(0x2F8CA0, 0)

print('== telem16 / task 023: virtual controllers on ports 0-3, rumble off, PC input')
FAKE = 0x7AD00001; H = 0x276A4C; VP = S['OCC_telem_vp']
def vp_set(mask=0, excl=0, want=0): E.mu.mem_write(VP, bytes([mask, excl, want]))
def vp_want(): return E.mem(VP + 2, 1)[0]
def vp_inj(port, n, pad=bytes(18)): E.mu.mem_write(VP + 4 + 20 * port, struct.pack('<H', n) + pad)
def vp_n(port): return struct.unpack('<H', E.mem(VP + 4 + 20 * port, 2))[0]
check('telem_vp: mask, excl, want, rsv, then 4 mailbox slots of 20 bytes (84 B)', S['OCC_telem_vp'] and 'OCC_telem_vpad' not in S)
for a_, want in [(0xE376E, 'tl_xgdc'), (0xE37C1, 'tl_xopen'), (0xE37A4, 'tl_xclose'), (0xE3647, 'tl_xclose'), (0xE36F7, 'tl_xset'), (0xE370B, 'tl_xset')]:
    check('CALL @%x -> %s' % (a_, want), E.r32(a_ + 1) == (S[want] - (a_ + 5)) & 0xffffffff)
TYP = 0x6F2000; INS_, REM_ = 0x6F2100, 0x6F2104
real = {}
def xgdc_stub(a): E.w32(a[1], real['ins']); E.w32(a[2], real['rem']); return real['ins'] | real['rem']
E.stubs[0x1D129F] = ('XGetDeviceChanges', 3, xgdc_stub)
def gdc(mask, excl, hs, present=0, ins=0, rem=0):
    """tl_xgdc with Halo's four handles `hs`, [type+0] = `present` (real pads connected now), the real call's ins / rem bits
    -> (ins, rem, return value, want bits)"""
    vp_set(mask, excl, 0)
    for k in range(4): E.w32(H + 4 * k, hs[k])
    E.w32(TYP, present); real.update(ins=ins, rem=rem)
    E.call(S['tl_xgdc'], args=(TYP, INS_, REM_)); return E.r32(INS_), E.r32(REM_), E.mu.reg_read(UC_X86_REG_EAX), vp_want()
REAL = lambda p: 0x80001230 + p
for p in range(4):                                           # the option-B table, one port at a time (p is the only masked port)
    b = 1 << p; hs = lambda h: [h if k == p else 0 for k in range(4)]; F = FAKE + p
    check('port %d: masked, no pad, nothing open -> open the fake (want)' % p, gdc(b, 0, hs(0)) == (b, 0, b, b))
    check('port %d: masked, real pad just unplugged -> close it + open the fake' % p, gdc(b, 0, hs(REAL(p)), rem=b) == (b, b, b, b))
    check('port %d: masked, fake open, no pad, stale real bits -> kept, bits hidden' % p, gdc(b, 0, hs(F), ins=b, rem=b) == (0, 0, 0, b))
    check('port %d: masked, pad plugged into the fake port -> close fake + open real' % p, gdc(b, 0, hs(F), present=b, ins=b) == (b, b, b, 0))
    check('port %d: masked, real pad open and connected -> untouched, no fake' % p, gdc(b, 0, hs(REAL(p)), present=b) == (0, 0, 0, 0))
    check('port %d: masked, real pad open, real swap in the same call -> passed on' % p, gdc(b, 0, hs(REAL(p)), present=b, ins=b, rem=b) == (b, b, b, 0))
    check('port %d: exclusive, real pad open -> close it + open the fake' % p, gdc(b, b, hs(REAL(p)), present=b) == (b, b, b, b))
    check('port %d: exclusive, fake open, real pad plugged -> kept, real bits hidden' % p, gdc(b, b, hs(F), present=b, ins=b, rem=b) == (0, 0, 0, b))
    check('port %d: mask cleared, fake open, real pad present -> close fake, reopen real' % p, gdc(0, 0, hs(F), present=b) == (b, b, b, 0))
    check('port %d: mask cleared, fake open, nothing plugged -> close fake only' % p, gdc(0, 0, hs(F)) == (0, b, b, 0))
    check('port %d: not masked, real pad -> stock (bits pass through)' % p, gdc(0, 0, hs(REAL(p)), present=b, ins=b, rem=0xF ^ b) == (b, 0xF ^ b, 0xF, 0))
    check('port %d: exclusive without mask does nothing' % p, gdc(0, b, hs(REAL(p)), present=b) == (0, 0, 0, 0))
check('mixed: port 0 real (masked), port 3 empty (masked) -> only port 3 gets a fake', gdc(0x9, 0, [REAL(0), 0, 0, 0], present=1) == (8, 0, 8, 8))
check('mixed: ports 0-2 masked (0 real, 1 fake, 2 empty), 3 unmasked: 2 gets a fake, port 3 passes',
      gdc(0x7, 0, [REAL(0), FAKE + 1, 0, REAL(3)], present=0x9, ins=0x8, rem=0) == (4 | 8, 0, 12, 6))
check('mixed: port 3 not masked keeps its real change bits while port 1 swaps fake -> real',
      gdc(0x3, 0, [REAL(0), FAKE + 1, 0, REAL(3)], present=0xB, ins=0x8) == (0xA, 2, 0xA, 0))
check('all four masked, nothing plugged -> four fakes', gdc(0xF, 0, [0, 0, 0, 0]) == (0xF, 0, 0xF, 0xF))
check('all masked, all fakes open, no real change -> quiet (return 0)', gdc(0xF, 0, [FAKE, FAKE + 1, FAKE + 2, FAKE + 3]) == (0, 0, 0, 0xF))
vp_set()
del E.stubs[0x1D129F]
opened = []; E.stubs[0x1D130C] = ('XInputOpen', 4, lambda a: opened.append(a[1]) or 0x80005678)
vp_set(0, 0, 0b0101)
got_ = []
for p in range(4): E.call(S['tl_xopen'], args=(TYP, p, 0, 0)); got_.append(E.mu.reg_read(UC_X86_REG_EAX))
check('XInputOpen: the fake 0x7AD00001 + p only for "want" ports (0, 2), no XAPI call; others real',
      got_ == [FAKE, 0x80005678, FAKE + 2, 0x80005678] and opened == [1, 3], (list(map(hex, got_)), opened))
vp_set(0, 0, 0); opened.clear(); E.call(S['tl_xopen'], args=(TYP, 0, 0, 0)); h_ = E.mu.reg_read(UC_X86_REG_EAX)
check('XInputOpen: nothing wanted -> real (the fake is never handed out by the mask alone)', h_ == 0x80005678 and opened == [0])
E.call(S['tl_xopen'], args=(TYP, 9, 0, 0)); vp_set()
closed = []; E.stubs[0x1D1381] = ('XInputClose', 1, lambda a: closed.append(a[0]))
for p in range(4): E.call(S['tl_xclose'], args=(FAKE + p,))
E.call(S['tl_xclose'], args=(0x80005678,)); E.call(S['tl_xclose'], args=(FAKE + 4,))
check('XInputClose: all four fakes swallowed, real handles (and 0x7AD00005) passed on', closed == [0x80005678, FAKE + 4], closed)
sets = []; E.stubs[0x1D13FE] = ('XInputSetState', 2, lambda a: sets.append((a[0], E.mem(a[1] + 0x42, 4))) or 0)
FB = 0x6F2200; E.mu.mem_write(FB + 0x42, b'\xff\x7f\xff\x7f')
for p in range(4): E.call(S['tl_xset'], args=(FAKE + p, FB))
E.call(S['tl_xset'], args=(0x80005678, FB))
check('XInputSetState: all four fakes swallowed; rumble off -> motor speeds 0 on the real pad', sets == [(0x80005678, b'\0\0\0\0')], sets)
E.mu.mem_write(S['OCC_telem_norumble'], b'\0'); E.mu.mem_write(FB + 0x42, b'\xff\x7f\xff\x7f'); sets.clear(); E.call(S['tl_xset'], args=(0x80005678, FB))
check('rumble on (PC cmd 12 0): speeds untouched', sets == [(0x80005678, b'\xff\x7f\xff\x7f')])
E.mu.mem_write(S['OCC_telem_norumble'], b'\1')
for st_ in (0x1D130C, 0x1D1381, 0x1D13FE): del E.stubs[st_]
# tl_xin: neutral pad + packet number for every fake, no XAPI call
n_in = []; E.hk_in = E.mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: n_in.append(uc.reg_read(UC_X86_REG_ESP)), begin=S['OCC_telem_input'], end=S['OCC_telem_input'])
xcalls = []; E.stubs[0x1D138D] = ('XInputGetState', 2, lambda a: xcalls.append(a[0]) or 0)
for p in range(4):
    E.mu.mem_write(XS, b'\x05\0\0\0' + bytes([0xAB] * 18)); E.mu.reg_write(UC_X86_REG_EBP, H + 4 * p); E.call(S['tl_xin'], args=(FAKE + p, XS))
    st = E.mem(XS, 22)
    check('XInputGetState(fake, port %d): neutral pad, packet number bumped, no XAPI call' % p, st[4:] == bytes(18) and st[0] == 6 and E.mu.reg_read(UC_X86_REG_EAX) == 0 and not xcalls)
check('idle ports 1-3 make no telem_input call (port 0 does, on every read)', len(n_in) == 1, len(n_in))
# the mailbox: a press on one port reaches that port only, counts down, and a real pad's state is overlaid
pad = struct.pack('<H8s4h', 0x10, bytes([0, 255, 0, 0, 0, 0, 0, 0]), 0, 32767, 0, 0)            # START + B + left stick up
def rd(p, h): E.mu.reg_write(UC_X86_REG_EBP, H + 4 * p); E.call(S['tl_xin'], args=(h, XS)); return E.mem(XS + 4, 18)
vp_inj(2, 3, pad); n_in.clear()
r_ = [[rd(p, FAKE + p) for p in range(4)] for _ in range(4)]
check('mailbox port 2, n = 3: three reads carry the press on port 2 only, then neutral again',
      [r_[k][2] for k in range(4)] == [pad] * 3 + [bytes(18)] and all(r_[k][p] == bytes(18) for k in range(4) for p in (0, 1, 3)))
check('mailbox: n counted down to 0; telem_input called for port 0 x 4 and port 2 x 3', vp_n(2) == 0 and len(n_in) == 4 + 3, len(n_in))
E.stubs[0x1D138D] = ('XInputGetState', 2, lambda a: E.mu.mem_write(a[1], xstate(0x1, 7)) or 0)
vp_inj(1, 2, pad)
check('mailbox over a REAL pad (port 1): the press wins for n reads, then the real state is back',
      [rd(1, 0x80001231) for _ in range(3)] == [pad, pad, xstate(0x1, 7)[4:]] and vp_n(1) == 0)
pad2 = struct.pack('<H8s4h', 0x20, bytes(8), 5, 0, 0, 0)
vp_inj(3, 5, pad); vp_inj(3, 2, pad2)
check('a new press replaces the old one (one 20-byte write)', [rd(3, FAKE + 3) for _ in range(3)] == [pad2, pad2, bytes(18)])
del E.stubs[0x1D138D]
inbox.append((b'HTLMI' + pad + struct.pack('<H', 3), PC)); E.call(S['OCC_telem_net_tick'])
check("PC 'I' input still drives port 0 (slot 0): 3 reads carry it, then neutral", [rd(0, FAKE) for _ in range(4)] == [pad] * 3 + [bytes(18)] and vp_n(0) == 0)
cmd(13, 1); E.call(S['OCC_telem_net_tick'])
check('PC cmd 13 val 1 = port 0 auto (mask 1, excl 0), as the agent\'s `vpad on=true`', E.mem(VP, 2) == bytes([1, 0]), E.mem(VP, 4))
cmd(13, 0x39); E.call(S['OCC_telem_net_tick'])
check('PC cmd 13: val & 15 = mask, bits 4-7 = exclusive', E.mem(VP, 2) == bytes([9, 3]), E.mem(VP, 4))
cmd(13, 0); E.call(S['OCC_telem_net_tick'])
check('PC cmd 13 val 0 = all off', E.mem(VP, 2) == bytes([0, 0]))
# the watchdog: no packet from the PC for 120 s clears the mask, the exclusive bits and every press in flight
vp_set(0xF, 0x1, 0); vp_inj(0, 50, pad); vp_inj(2, 60, pad); vp_inj(3, 70, pad)
for _ in range(580): frame(frame_ms=200.0)                                    # 116 s of 200 ms frames, no packet
check('watchdog: 116 s without the PC -> nothing cleared yet', E.mem(VP, 2) == bytes([0xF, 1]) and vp_n(2) == 60)
for _ in range(30): frame(frame_ms=200.0)                                     # past 120 s
check('watchdog: 120 s without the PC -> mask, exclusive and every n cleared', E.mem(VP, 2) == bytes([0, 0]) and all(vp_n(k) == 0 for k in range(4)), E.mem(VP, 12))
E.stubs[0x1D129F] = ('XGetDeviceChanges', 3, xgdc_stub)
check('watchdog: the next device-change call closes the fakes and reopens the reals',
      gdc(E.mem(VP, 1)[0], 0, [FAKE, REAL(1), FAKE + 2, 0], present=0x4, ins=0, rem=0) == (4, 5, 5, 0))
del E.stubs[0x1D129F]
cmd(13, 3); E.call(S['OCC_telem_net_tick'])
for _ in range(500): frame(frame_ms=200.0)                                    # 100 s
cmd(13, 3); E.call(S['OCC_telem_net_tick'])                                   # a packet from the PC restarts the 120 s
for _ in range(500): frame(frame_ms=200.0)                                    # 100 s more (200 s since the first packet)
check('watchdog: any packet from the PC restarts the 120 s', E.mem(VP, 1)[0] == 3)
vp_set(); E.mu.hook_del(E.hk_in)
print('== file fallback (no PC)')
for _ in range(200): frame()                    # > 5 s: client forgotten
check('client forgotten after 5 s of silence', E.r32(S['OCC_telem_stat'] + 4) == 0)
sent.clear(); E.mu.mem_write(S['OCC_telem_on'], b'\1')
for _ in range(100): frame()
E.mu.mem_write(S['OCC_telem_on'], b'\0'); frame()
check('capture with no PC: nothing sent, ring holds the batches, flush requested', not sent and E.r32(S['OCC_telem_ring_n']) >= 6 and E.mem(S['OCC_telem_flush_req'], 1)[0] == 1)
files = {}; cur = {}
def ntcreate(a):
    h_ptr, oa, disp = a[0], a[2], a[7]
    ostr = E.r32(oa + 4); ln = struct.unpack('<H', E.mem(ostr, 2))[0]; name = E.mem(E.r32(ostr + 4), ln).decode()
    if disp == 2 and name in files: return 0xC0000035
    files[name] = b''; hid = 0x100 + len(cur); cur[hid] = name; E.w32(h_ptr, hid); return 0
def ntwrite(a):
    name = cur[a[0]]; files[name] = files.get(name, b'') + E.mem(a[5], a[6]); return 0
for nm, addr, n, fn in [('NtCreateFile', EMU_STUB + 0xF100, 9, ntcreate), ('NtWriteFile', EMU_STUB + 0xF200, 8, ntwrite), ('NtClose', EMU_STUB + 0xF400, 1, None)]:
    E.stubs[addr] = (nm, n, fn); E.w32(S['ptr_' + nm], addr)
rn = E.r32(S['OCC_telem_ring_n'])
E.call(S['telem_file_tick'])
open(_OUT + '/telem_file.bin', 'wb').write(files.get('\\??\\D:\\telem0000.bin', b''))
check('ring written to \\??\\D:\\telem0000.bin, request cleared', list(files) == ['\\??\\D:\\telem0000.bin'] and E.mem(S['OCC_telem_flush_req'], 1)[0] == 0)
data = files.get('\\??\\D:\\telem0000.bin', b'')
bs = [struct.unpack_from('<IHHI', data, i) for i in range(0, len(data), 1040)]
check('file = %d whole batches, all HTLM, batch seq ascending' % rn, len(data) == rn * 1040 and all(b[0] == 0x4D4C5448 for b in bs) and [b[3] for b in bs] == sorted(b[3] for b in bs))
files.clear(); E.mu.mem_write(S['OCC_telem_on'], b'\1')
for _ in range(300 * 16 + 40): frame()           # ~300 batches: overfill the 256-batch ring
E.mu.mem_write(S['OCC_telem_on'], b'\0'); frame(); E.call(S['telem_file_tick'])
data = files.get('\\??\\D:\\telem0001.bin', b''); bs = [struct.unpack_from('<IHHI', data, i) for i in range(0, len(data), 1040)]
check('wrapped ring: 256 batches, oldest first, contiguous seq', len(bs) == 256 and all(bs[i + 1][3] == bs[i][3] + 1 for i in range(255)))

print('== CPU slow-down burn points (telem13)')
def bp_reset(ago_ms, waits_ms):                # last burn point ago_ms back, waits_ms of waits since then
    E.w32(S['g_tl_bp'], (E.T - int(ago_ms * 1000 * TPU)) & 0xffffffff); E.w32(S['g_tl_bpw'], (E.r32(S['g_wait_all']) - int(waits_ms * 1000 * TPU)) & 0xffffffff)
def point(lim):
    t0 = E.T; E.call(S['telem_burn'] if lim else S['telem_burn_pt'], eax=0); return (E.T - t0) / TPU / 1000.0
E.mu.mem_write(S['OCC_pf_pmc_ok'], b'\0'); E.w32(S['g_tl_burn'], 0)
E.w32(S['g_slow_pm'], 2000); E.w32(S['g_slow_mode'], 0)
bp_reset(10, 4); b = point(1)
print('  pm 2000, busy 6 ms at lim_wrap -> burnt %.2f ms' % b)
check('lim_wrap point: burn = busy x (pm - 1000) / 1000 = 6 ms', abs(b - 6.0) < 0.2 and abs(E.r32(S['g_tl_burn']) / TPU / 1000.0 - 6.0) < 0.2)
bp_reset(5, 0); b = point(0)
check('mode 0 (end-only): a marker point does not burn', b < 0.05, b)
bp_reset(3, 0); b = point(1)
check('mode 0: lim_wrap burns everything pending (marker span 5 ms + its own 3 ms)', abs(b - 8.0) < 0.2, b)
E.w32(S['g_slow_mode'], 1); bp_reset(5, 1); b = point(0)
check('mode 1: a marker point burns its own busy span (4 ms x 1.0)', abs(b - 4.0) < 0.2, b)
bp_reset(0, 0); E.T += int(3000 * TPU); b = point(1)
check('... and the next point only the CPU time since it (3 ms)', abs(b - 3.0) < 0.2, b)
E.w32(S['g_slow_pm'], 1000); bp_reset(10, 0); b = point(1)
check('pm 1000: no burn', b < 0.05)
E.w32(S['g_slow_pm'], 1500); bp_reset(2, 5); b = point(1)
check('waits > elapsed (busy <= 0): no burn', b < 0.05)
# PMC model: 6 ms busy, 20000 L2 misses x 160 cycles (= 2.29 ms at 1400) of stall -> burn (6 - 2.29) x 0.91
E.mu.mem_write(S['OCC_pf_pmc_ok'], b'\1'); E.w32(S['OCC_pf_pmc'], 1); E.w32(S['OCC_pf_pmc'] + 4, 1); E.w32(S['OCC_pf_pmc'] + 24, 1); E.w32(S['OCC_pf_pmc'] + 56, 0); E.w32(S['OCC_pf_pmc'] + 60, 0); E.w32(S['g_slow_pm'], 1910); E.w32(S['g_slow_mode'], 3); E.w32(S['g_tl_memcyc'], 160)
E.PMC = [1000, 5000]; bp_reset(0, 0); point(0)                    # (sync the point's PMC baselines)
E.w32(S['g_tl_l2'], 0); E.w32(S['g_tl_bo'], 0); E.w32(S['g_tl_busy'], 0)
E.PMC = [21000, 9000]; bp_reset(6, 0); b = point(1)
want = (6.0 - 20000 * 160 / TPU / 1000.0) * 0.91
check('mode 3 (PMC): burn = (busy - L2 misses x memcyc) x (pm - 1000)/1000 = %.2f ms' % want, abs(b - want) < 0.2, round(b, 2))
check('per-frame totals: L2 misses 20000, bus-outstanding 4000, busy ~6 ms', E.r32(S['g_tl_l2']) == 20000 and E.r32(S['g_tl_bo']) == 4000 and abs(E.r32(S['g_tl_busy']) / TPU / 1000.0 - 6.0) < 0.2)
E.mu.reg_write(UC_X86_REG_EBP, E.T & 0xffffffff); E.call(S['telem_frame_start'])
check('frame start: totals -> *_last, reset, burn point = this Present', E.r32(S['g_tl_l2_last']) == 20000 and E.r32(S['g_tl_l2']) == 0 and E.r32(S['g_tl_burn']) == 0 and E.r32(S['g_tl_bp']) == E.T & 0xffffffff)
E.w32(S['g_slow_pm'], 1000); E.w32(S['g_slow_mode'], 1); E.mu.mem_write(S['OCC_pf_pmc_ok'], b'\0')

print('== ini: cpu_slow')
E.w32(S['g_slow_pm'], 1000)
E.mu.mem_write(S['g_ini_buf'], b'cpu_slow=191\r\ndyn_test=0\r\n\0')
E.call(S['ini_extra_load'])
check('cpu_slow=191 -> g_slow_pm 1910', E.r32(S['g_slow_pm']) == 1910)
E.mu.mem_write(S['g_ini_buf'], b'cpu_slow=50\r\n\0'); E.call(S['ini_extra_load'])
check('cpu_slow=50 (below 100) ignored', E.r32(S['g_slow_pm']) == 1910)
E.call(S['ini_save']) if False else None
if 'tl_dc_dip' in S:
    print('== gov10 draw-call counter (DrawIndexedVertices / DrawVertices entry hooks)')
    b = E.mem(0x1842D0, 5); b2 = E.mem(0x184230, 5)
    ok1 = b[0] == 0xE9 and 0x1842D5 + struct.unpack('<i', b[1:])[0] == S['tl_dc_dip'] and b2[0] == 0xE9 and 0x184235 + struct.unpack('<i', b2[1:])[0] == S['tl_dc_dv']
    E.w32(S['OCC_pbc_on'], 0) if 'OCC_pbc_on' in S else None   # (stock path: the replay is on by default since gov10i)
    E.w32(S['tl_dc_phase'], 3); n0 = E.r32(S['tl_dc_n'] + 12); i0 = E.r32(S['tl_dc_idx'] + 12)
    sp = 0x50F000 - 16; E.w32(sp, EMU_RET); E.w32(sp + 4, 5); E.w32(sp + 8, 300); E.w32(sp + 12, 0x80001000)
    if 'tl_dc_rec' in S: E.w32(S['tl_dc_rec'], 1); E.w32(S['tl_dc_ri'], 0)
    E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_EBP, 0x1111); E.mu.emu_start(0x1842D0, 0x1842D6, count=1000)
    if 'tl_dc_rec' in S:
        check('draw record ring: (phase 3, indices 0x80001000, count 300), one record', struct.unpack('<3I', E.mem(S['tl_dc_ring'], 12)) == (3, 0x80001000, 300) and E.r32(S['tl_dc_rec']) == 0 and E.r32(S['tl_dc_ri']) == 1)
    ok2 = E.r32(S['tl_dc_n'] + 12) == n0 + 1 and E.r32(S['tl_dc_idx'] + 12) == i0 + 300 and E.mu.reg_read(UC_X86_REG_ESP) == sp - 12 and E.mu.reg_read(UC_X86_REG_EBP) == sp - 4
    check('JMPs at both entries; DrawIndexedVertices counted in the current phase (+1 draw, +300 indices), stock prologue re-run', ok1 and ok2)
if 'rt74_rt' in S:
    print('== task 074 render-target map probe (rt74_*: 0x7E8A0 / 0x7E790 / 0x1812C0 counted per caller, case, phase)')
    B = S['rt74_blk']
    def jmp_to(a, t): b = E.mem(a, 5); return b[0] == 0xE9 and a + 5 + struct.unpack('<i', b[1:])[0] == t
    check('JMPs at 0x7E8A0 -> rt74_rt and 0x1812C0 -> rt74_srt; magic RT74', jmp_to(0x7E8A0, S['rt74_rt']) and jmp_to(0x1812C0, S['rt74_srt'])
          and E.mem(B, 4) == b'RT74' and S['rt74_arm'] == B + 4)
    def rt_call(case, depth, caller, phase):                     # stop at the jump back into 0x7E8A0
        E.w32(S['tl_dc_phase'], phase); sp = 0x50F000 - 16; E.w32(sp, caller)
        E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_EDI, 0xABCD0000 | case); E.mu.reg_write(UC_X86_REG_EAX, 0x12345600 | depth)
        E.mu.emu_start(0x7E8A0, 0x7E8A6, count=2000)
        return (E.mu.reg_read(UC_X86_REG_ESP) == sp - 0x34 and E.mu.reg_read(UC_X86_REG_ECX) == case
                and E.mu.reg_read(UC_X86_REG_EAX) == 0x12345600 | depth and E.mu.reg_read(UC_X86_REG_EDI) == 0xABCD0000 | case)
    def tex_call(case, stage, caller, phase):                    # screen_tex_hook with a case != 0: to the displaced prologue
        E.w32(S['tl_dc_phase'], phase); sp = 0x50F000 - 16; E.w32(sp, caller); E.w32(sp + 4, stage)
        E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_ECX, case)
        E.mu.emu_start(0x7E790, 0x7E795, count=2000)
        return E.mu.reg_read(UC_X86_REG_ESP) == sp - 8 and E.mu.reg_read(UC_X86_REG_ECX) == case
    SURF = 0x508000
    def srt_call(surf, zeta, caller, phase, data):
        E.w32(S['tl_dc_phase'], phase); E.mu.mem_write(SURF, struct.pack('<6I', 0x50001, data, 0, 0x11229, 0x4F2CF4FF, 0))
        sp = 0x50F000 - 16; E.w32(sp, caller); E.w32(sp + 4, surf); E.w32(sp + 8, zeta)
        E.mu.reg_write(UC_X86_REG_ESP, sp); E.mu.reg_write(UC_X86_REG_EBP, 0x7777)
        E.mu.emu_start(0x1812C0, 0x1812C5, count=2000)
        return E.mu.reg_read(UC_X86_REG_ESP) == sp - 0x28 and E.r32(sp - 0x28) == 0x7777
    ok0 = rt_call(1, 0, 0x7D3A8, 18) and E.r32(B + 0x10) == 0           # not armed: nothing counted
    E.w32(B + 4, 2); E.call(S['rt74_frame'])
    ok1 = E.r32(B + 8) == 2 and E.r32(B + 4) == 0 and E.r32(B + 0xC) == 0
    check('idle: no count; arm 2 -> left 2, frames 0, arm word taken', ok0 and ok1)
    ok = rt_call(1, 0, 0x7D3A8, 18) and rt_call(1, 0, 0x7D3A8, 18) and rt_call(0, 1, 0x801B8, 0) and tex_call(1, 2, 0x7D869, 18)
    ok = ok and srt_call(SURF, 0x19199C, 0x7E91E, 18, 0x1000000) and srt_call(SURF, 0x19199C, 0x7E91E, 18, 0x1400000)
    sites = [struct.unpack('<3I', E.mem(B + 0x20 + 12 * i, 12)) for i in range(E.r32(B + 0x10))]
    check('sites: RT case 1 no depth phase 18 x2, RT case 0 + depth phase 0, TEX case 1 stage 2 phase 18 (kind 1)', ok and sites == [
        (0x7D3A8, 0x0000112, 2), (0x801B8, 0x0010000, 1), (0x7D869, 0x1020112, 1)], [(hex(a), hex(k), n) for a, k, n in sites])
    surfs = [struct.unpack('<7I', E.mem(B + 0x260 + 28 * i, 28)) for i in range(E.r32(B + 0x14))]
    check('surfaces: (surface, phase 18) twice with a rotated Data (flag 1), Size / Format / zeta / caller kept',
          len(surfs) >= 1 and surfs[0] == (SURF, 0x1000000, 0x4F2CF4FF, 0x11229, 0x19199C, 0x7E91E, 18 | 1 << 8 | 2 << 16), [[hex(v) for v in s] for s in surfs])
    E.mu.mem_write(0x509000, struct.pack('<5I', 0x40001, 0x2000000, 0, 0x11229, 0x271DF27F)); E.w32(0x2E35AC, 0x509000)
    E.call(S['rt74_frame']); f1 = E.r32(B + 0xC); E.call(S['rt74_frame'])
    ok2 = f1 == 1 and E.r32(B + 0xC) == 2 and E.r32(B + 8) == 0 and struct.unpack('<2I', E.mem(B + 0x3B0 + 16, 8)) == (0x11229, 0x271DF27F)
    n_s = E.r32(B + 0x10); rt_call(2, 0, 0x6AAD7, 3)
    check('2 frames counted, then closed (no more counts); texture headers snapshot ([0x2E35AC] Format / Size)', ok2 and E.r32(B + 0x10) == n_s)
    E.w32(0x2E35AC, 0)
# task 076 (BUG-040): the trap reports a fatal context ('K' crash report) and skips the SMBus write; an ordinary reboot request is unchanged
if 'OCC_telem_fatal_trap' in S:
    print('== task 076: fatal-trap report in cold_boot_handler')
    irql = [0]; smb = []; txd = []; bugc = []
    kexport(103, 'KeGetCurrentIrql', 0, lambda a: irql[0])
    kexport(96, 'KeBugCheckEx', 5, lambda a: bugc.append(tuple(a)))
    SMB = EMU_STUB + 0xF600; E.w32(S['ptr_HalWriteSMBusValue'], SMB); E.stubs[SMB] = ('HalWriteSMBusValue', 4, lambda a: smb.append(tuple(a)) or 0)
    E.stubs[0x1B40D4] = ('xnet_tx_dpc', 0, lambda a: txd.append(1))
    rst = []; RSTS = [S['cold_boot_handler.ord_reset'], S['smc_reset_polled']] if 'smc_reset_polled' in S else [S['cold_boot_handler.reset']]
    for RST in RSTS: E.stubs[RST] = ('reset', 0, lambda a: (rst.append(1), E.mu.emu_stop()) and 0)   # (never returns on HW)
    E.mu.mem_write(S['OCC_telem_pc_mac_ok'], b'\1'); E.w32(S['OCC_telem_fatal_spin'], 1)
    mmv0 = E.stubs[0x80030AE0]; E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: 1 if 0x500000 <= a[0] < 0x510000 or 0x10000 <= a[0] < 0x460000 else 0)   # (the whole emulated stack)
    for b in (0xFD002000, 0xFD003000, 0xFD400000, 0xFD401000):         # NV2A PFIFO / PGRAPH pages the crash report reads (BUG-040 22:15)
        try: E.mu.mem_map(b, 0x1000)
        except Exception: pass
    E.w32(0xFD400100, 0x00100000); E.w32(0xFD400704, 0x000017D0)
    def trap(routine, ef, lvl):
        irql[0] = lvl; del smb[:]; del rst[:]; n1 = len(sent); f0 = E.r32(S['OCC_telem_fatal_n'])
        E.mu.reg_write(UC_X86_REG_EFLAGS, ef); E.call(S['cold_boot_handler'], args=(routine,))
        k = [d for d, _ in sent[n1:] if d[4:5] == b'K']
        if k and routine == 4: check('report has the NV2A PGRAPH error registers', b'nv2a pgraph 00100000' in b''.join(k) and b' 000017d0' in b''.join(k))
        return k, E.r32(S['OCC_telem_fatal_n']) - f0
    k, nf = trap(1, 0x202, 0)
    check('ordinary reboot (routine 1, IF set, PASSIVE): SMC reset command as before, no report', smb == [(0x20, 2, 0, 1)] and rst == [1] and not k and nf == 0, (smb, len(k), nf))
    k, nf = trap(4, 0x202, 0)
    txt = b''.join(d[8:] for d in sorted(k[:len(k) // 3], key=lambda d: d[6])) if k else b''
    parts = k[0][5] if k else 0
    check('fatal-error reboot (routine 4): report sent 3 x %d parts, NO SMBus write, reset reached' % parts,
          not smb and rst == [1] and nf == 1 and parts >= 2 and len(k) == 3 * parts and all(d[:4] == b'HTLM' for d in k), (len(k), parts, smb))
    check('... report text: routine / caller / irql / cr2, the breadcrumbs and a stack dump',
          txt[256:].startswith(b'BUG040 HRTF TRAP') and b'routine=00000004' in txt and b'ret=' in txt and b'irql=' in txt and b'cr2=' in txt
          and b'fr current=' in txt and b'stack from' in txt and txt.count(b'\n') > 20, txt[:120])
    k, nf = trap(2, 0x002, 0)
    check('quick reboot with interrupts OFF (a DPC / bugcheck context): treated as fatal', not smb and rst == [1] and nf == 1 and k, (smb, nf))
    k, nf = trap(1, 0x202, 2)
    check('reboot at DISPATCH_LEVEL: treated as fatal', not smb and rst == [1] and nf == 1 and k, (smb, nf))
    E.w32(S['OCC_telem_bugcheck_req'], 0x43475542); E.call(S['OCC_telem_net_tick'])
    check("poke telem_bugcheck_req 'BUGC': KeBugCheckEx(0xB0400076, presents, 'BUGC', 0, 0) once, request cleared",
          len(bugc) == 1 and bugc[0][0] == 0xB0400076 and bugc[0][2] == 0x43475542 and E.r32(S['OCC_telem_bugcheck_req']) == 0, bugc)
    E.w32(S['OCC_telem_bugcheck_req'], 0x12345678); E.call(S['OCC_telem_net_tick'])
    check('any other value: ignored', len(bugc) == 1 and E.r32(S['OCC_telem_bugcheck_req']) == 0x12345678)
    E.w32(S['OCC_telem_bugcheck_req'], 0)
    for RST in RSTS: del E.stubs[RST]
    E.stubs[0x80030AE0] = mmv0
    del E.stubs[SMB]; del E.stubs[0x1B40D4]
# task 076 b40d: KeBugCheckEx / KeBugCheck hooked at Present 600 (never at boot); the record goes to a persistent page (magic + CRC),
# optionally to the PC, then WBINVD + the polled SMC reset; the next session finds it, writes D:\bug040_kbc.txt and sends it.
# The deploy path is emulated too: arm, kexec (unhook), a fresh image (zeroed state) arms again; a stale hook is left alone.
if 'OCC_telem_kbc_entry' in S:
    print('== task 076: KeBugCheckEx hook + persistent record (b40d)')
    import zlib
    from crashlog import render_report
    E.w32(0x80011000 + 0x14, 400)                                           # export count (fr_kimport range-checks the ordinal)
    KPG = 0x7E0000; E.mu.mem_map(KPG, 0x1000); calloc = []; allow = [0x06000000]
    def mm_alloc(a):
        calloc.append(tuple(a)); return KPG if a[1] in allow else 0
    kexport(166, 'MmAllocateContiguousMemoryEx', 5, mm_alloc)
    kexport(181, 'MmQueryStatistics', 1, lambda a: E.w32(a[0] + 4, 0x8000) or 0)
    KEX, KBC = 0x80031000, 0x80031100
    ORIG_EX, ORIG_BC = bytes.fromhex('558bec83ec18'), bytes.fromhex('558bec6a006a')
    E.mu.mem_write(KEX, ORIG_EX); E.mu.mem_write(KBC, ORIG_BC)
    kexport(96, 'KeBugCheckEx', 5, False, addr=KEX); kexport(95, 'KeBugCheck', 1, False, addr=KBC)
    def fresh_image():                                                       # what a new image starts with (its own .bss)
        for sym, n in (('OCC_telem_kbc_page', 1), ('OCC_telem_kbc_state', 1), ('OCC_telem_kbc_fn', 2), ('OCC_telem_kbc_prev', 8)): E.mu.mem_write(S[sym], bytes(4 * n))
    def present(n): E.w32(S['OCC_telem_presents'], n - 1); E.call(S['OCC_telem_net_tick'])
    E.mu.mem_write(KPG, bytes(0x1000)); fresh_image()
    check('telem_boot stores only the entry addresses (no kernel call at boot)', E.r32(S['OCC_telem_kbc_entry']) == S['kbc_entry_ex'] and E.r32(S['OCC_telem_kbc_entry'] + 4) == S['kbc_entry'] and E.r32(S['OCC_telem_kbc_state']) == 0)
    present(599)
    check('Present 599: not armed yet', E.r32(S['OCC_telem_kbc_state']) == 0 and E.mem(KEX, 6) == ORIG_EX)
    present(600); st = E.r32(S['OCC_telem_kbc_state'])
    check('Present 600: hooks in, page at the first candidate (0x06000000, 4 KB aligned, cached RW), 128 MB seen',
          st & 0x803 == 0x803 and calloc[-1] == (0x1000, 0x06000000, 0x06000FFF, 0x1000, 4) and E.r32(S['OCC_telem_kbc_prev'] + 20) == 0x8000
          and E.mem(KEX, 6) == b'\x68' + struct.pack('<I', S['kbc_entry_ex']) + b'\xc3' and E.mem(KBC, 6) == b'\x68' + struct.pack('<I', S['kbc_entry']) + b'\xc3', (hex(st), calloc[-1:]))
    n0 = len(calloc); present(601)
    check('armed once (no second reservation / patch)', len(calloc) == n0)
    rst = []; E.stubs[S['smc_reset_polled']] = ('smc_reset_polled', 0, lambda a: (rst.append(1), E.mu.emu_stop()) and 0)   # (never returns on HW)
    E.w32(S['OCC_telem_kbc_mode'], 1); n1 = len(sent)
    mmv = E.stubs[0x80030AE0]; E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: 1 if 0x500000 <= a[0] < 0x50F000 or 0x10000 <= a[0] < 0x460000 else 0)
    E.w32(S['OCC_telem_kbc_nest'], 0)
    E.call(KEX, args=(0xB0400076, 0x111, 0x43475542, 0x333, 0x444))
    txt = E.mem(KPG + 16, E.r32(KPG + 4))
    kk = [d for d, _ in sent[n1:] if d[4:5] == b'K']
    check('KeBugCheckEx(0xB0400076, ...): record B40K + CRC-32, code / params / caller / irql / cr2 / stack, SMC reset reached',
          E.r32(KPG) == 0x4B303442 and E.r32(KPG + 8) == zlib.crc32(txt) & 0xffffffff and rst == [1]
          and txt[256:].startswith(b'BUG040 KBC (task 076)') and b'export=00000060' in txt and b'code=b0400076' in txt and b'p2=43475542' in txt
          and b'caller=' in txt and b'cr2=' in txt and b'stack from' in txt, txt[:120])
    check('... telem_kbc_mode 1: the same text to the PC as 3 x K parts', kk and len(kk) % 3 == 0 and b''.join(d[8:] for d in sorted(kk[:len(kk) // 3], key=lambda d: d[6])) == txt, len(kk))
    import re as _re
    m_ = _re.search(rb'stack from ([0-9a-f]{8})', txt); sp_ = int(m_.group(1), 16) if m_ else 0; nd = len(_re.findall(rb' [0-9a-f]{8}', txt.split(b'stack from')[1].split(b'\n', 1)[1].split(b'caller=')[0])) if m_ else -1
    check('HW 11-12 fix: the stack dump stops at the first page MmIsAddressValid refuses (no read past the stack top)',
          sp_ and nd == (0x50F000 - sp_) // 4 and b'dwords %08x' % nd in txt, (hex(sp_), nd))
    del rst[:]; n1 = len(sent); E.call(KEX, args=(0x0A, 0xD00A3000, 0xFF, 0, 0x3DB25E))
    check('a second entry (a stop inside the report): straight to the reset, the first record kept, nothing sent',
          rst == [1] and E.mem(KPG + 16, E.r32(KPG + 4)) == txt and not [d for d, _ in sent[n1:] if d[4:5] == b'K'])
    E.stubs[0x80030AE0] = mmv
    del rst[:]; E.w32(S['OCC_telem_kbc_mode'], 0); n1 = len(sent); E.w32(S['OCC_telem_kbc_nest'], 0)
    E.call(KBC, args=(0xDEAD,))
    txt = E.mem(KPG + 16, E.r32(KPG + 4))
    check('KeBugCheck(0xDEAD) (mode 0): record export=5f code=0000dead, nothing sent, SMC reset reached',
          b'export=0000005f' in txt and b'code=0000dead' in txt and rst == [1] and not [d for d, _ in sent[n1:] if d[4:5] == b'K'])
    E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: int(0x500000 <= a[0] < 0x50F000 or 0x10000 <= a[0] < 0x460000))
    # Task 131b: a full ring must not crowd out the saved CPU registers (beyond the old text cutoff).
    capture_sp, ctx, saved_sp = 0x50D000, 0x50D020, 0x50E800
    E.mu.mem_write(capture_sp, bytes(0x400)); E.w32(capture_sp, 0x18A761)
    for i, v in enumerate((0x1E, 0x80000003, 0x18A760, 0, 0xDEADBEEF)): E.w32(capture_sp + 4 + 4 * i, v)
    regs = [0xD1, 0x51, 0xB1, 0xD2, 0xC1, 0xA1, 0xB2, 0x18A760, 8, 0x202, saved_sp, 0x10]
    E.w32(ctx, 0x1002B); E.mu.mem_write(ctx + 0x208, struct.pack('<12I', *regs))
    E.mu.mem_write(saved_sp, struct.pack('<16I', *range(0xABC000, 0xABC010)))
    for i in range(32): E.mu.mem_write(S['OCC_gown_ring'] + 16 * i, struct.pack('<4I', i + 1, 0x85000000 + 16 * i, 0x85000010 + 16 * i, 900 + i))
    E.w32(S['OCC_gown_ri'], 32); E.w32(S['OCC_gown_ck'] + 13 * 4, 932)
    pnv = capture_sp - 4; E.w32(pnv, 0xFD000000)
    E.mu.mem_write(S['OCC_gown_dpc'], bytes(96)); E.mu.mem_write(S['OCC_gown_fatal'], bytes(96))
    for off, v in ((0x400100, 0x100000), (0x400108, 2), (0x400704, 0x100), (0x400708, 0x31C), (0x3244, 0x5000010)):
        E.w32(0xFD000000 + off, v)
    E.call(S['OCC_gown_dpc_hook'], args=(pnv,))
    E.w32(0xFD400704, 0x1017D0); E.w32(0xFD400708, 0xDEAD1234); E.w32(0xFD400108, 0x10)
    E.call(S['OCC_gown_dpc_hook'], args=(pnv,))
    E.mu.mem_write(S['OCC_gown_ring'], bytes(512))  # handler history must survive later CPU activity
    E.w32(S['OCC_telem_kbc_nest'], 0)
    E.call(S['OCC_telem_kbc'], args=(capture_sp, 0, 0x202))
    capture = E.mem(KPG + 16, E.r32(KPG + 4)); rendered = render_report(capture)
    check('131b full 32-entry fatal ring: CRC-covered binary context + both short stacks remain present',
          zlib.crc32(capture) == E.r32(KPG + 8) and struct.unpack_from('<12I', capture, 48) == tuple(regs)
          and struct.unpack_from('<16I', capture, 160) == tuple(range(0xABC000, 0xABC010))
          and b'saved candidate edi=000000d1' in rendered and b'eip=0018a760' in rendered and b'esp=0050e800' in rendered
          and b'00000020:850001f0-85000200@000003a3' in rendered and len(capture) <= 0xEF0, rendered[-240:])
    check('131b report identifies terminal event after handled 0x100/0x31C; p4 remains an uninspected value',
          b'nsource=00000010 trapped_addr=001017d0 data_lo=dead1234' in rendered
          and b'p4=deadbeef' in rendered and b'p4 not dereferenced' in rendered
          and b'00000100 0000031c' in rendered and rendered.index(b'saved candidate') < rendered.index(b'gown fatal ring'))
    E.w32(ctx + 0x230, 0xDEADBEEF)
    E.w32(S['OCC_telem_kbc_nest'], 0); E.call(S['OCC_telem_kbc'], args=(capture_sp, 0, 0x202))
    refused_saved = E.mem(KPG + 16, E.r32(KPG + 4))
    check('131b invalid saved ESP retains registers but reads no saved stack',
          struct.unpack_from('<I', refused_saved, 88)[0] == 0xDEADBEEF
          and struct.unpack_from('<2I', refused_saved, 40) == (0xDEADBEEF, 0))
    # A plausible-looking CONTEXT straddling a refused page cannot be read or reported.
    E.stubs[0x80030AE0] = ('MmIsAddressValid', 1, lambda a: int(a[0] < 0x50E000))
    E.mu.mem_write(0x50DF00, bytes(0x100)); E.w32(0x50DF00, 0x18A761); E.w32(0x50DF20, 0x1002B)
    E.w32(S['OCC_telem_kbc_nest'], 0); E.call(S['OCC_telem_kbc'], args=(0x50DF00, 0, 0x202))
    bounded = E.mem(KPG + 16, E.r32(KPG + 4))
    check('131b context search stops before refused page and explicitly reports unavailable registers',
          struct.unpack_from('<I', bounded, 24)[0] == 64 and b'registers unavailable' in render_report(bounded))
    E.stubs[0x80030AE0] = mmv
    # Keep the complete synthetic crash for the existing relaunch / history checks below.
    E.mu.mem_write(KPG + 16, capture); E.w32(KPG + 4, len(capture)); E.w32(KPG + 8, zlib.crc32(capture)); txt = capture
    # deploy path: telem_file_tick -> telem_kexec (launch request) restores the exports before HalReturnToFirmware(2)
    hr = []; E.stubs[HRTF] = ('HalReturnToFirmware', 1, lambda a: hr.append(a[0]))
    E.mu.mem_write(HRTF, b'\x68' + struct.pack('<I', S['cold_boot_handler']) + b'\xc3'); E.mu.mem_write(S['OCC_telem_launch_req'], b'\1')
    E.call(S['telem_file_tick'])
    check('deploy (kexec): KeBugCheckEx / KeBugCheck restored before the quick reboot', hr[:1] == [2] and E.mem(KEX, 6) == ORIG_EX and E.mem(KBC, 6) == ORIG_BC, hr)
    del E.stubs[HRTF]; E.mu.mem_write(S['OCC_telem_launch_req'], b'\0')
    from fatx_sim import Fatx
    from crashlog import read_reports
    saved_exports = E.mem(0x80012000, 1600); saved_stubs = dict(E.stubs)
    history_fs = Fatx(E)
    E.w32(S['g_crash_buf'], 0x80D00000)
    fresh_image(); E.w32(KPG + 0xF08, 1234); present(600); st = E.r32(S['OCC_telem_kbc_state'])
    check('new image after the deploy: hooks in again, previous record valid (4) + canary found (8), last presents kept',
          st & 0x80F == 0x80F and E.r32(S['OCC_telem_kbc_prev'] + 4) == 1234 and E.mem(KEX, 1) == b'\x68', hex(st))
    n1 = len(sent)
    inbox.append((b'HTLMP', PC)); present(610); present(611)
    kk = [d for d, _ in sent[n1:] if d[4:5] == b'K']; st = E.r32(S['OCC_telem_kbc_state'])
    reports = read_reports(history_fs.files.get('\\??\\d:\\crash.log', ['', b''])[1])
    check('relaunch: crash.log slot holds KBC record, one K report, persistent record cleared',
          reports and reports[0]['body'] == txt and kk and b''.join(d[8:] for d in sorted(kk, key=lambda d: d[6])) == txt
          and st & 0x30 == 0x30 and not st & 4 and E.r32(KPG) == 0, (hex(st), len(reports)))
    # A second persisted report on another relaunch rotates rather than replacing the first.
    E.mu.mem_write(KPG + 16, txt); E.w32(KPG, 0x4B303442); E.w32(KPG + 4, len(txt)); E.w32(KPG + 8, zlib.crc32(txt))
    E.w32(S['OCC_telem_kbc_state'], (st | 4) & ~0x30)
    present(612)
    reports = read_reports(history_fs.files['\\??\\d:\\crash.log'][1])
    check('second relaunch report: two CRC-valid crash slots newest first', [r['seq'] for r in reports] == [2, 1])
    # HRTF fatal reports use the same persistent record and relaunch history.
    fatal_sp = 0x50E000; E.w32(fatal_sp, 0x123456); E.w32(fatal_sp + 4, 4)
    E.call(S['OCC_telem_fatal_trap'], args=(fatal_sp, 0x202))
    fatal_txt = E.mem(KPG + 16, E.r32(KPG + 4))
    check('fatal HRTF: persistent page holds CRC-valid report, no disk write in fatal context',
          E.r32(KPG) == 0x4B303442 and zlib.crc32(fatal_txt) == E.r32(KPG + 8)
          and fatal_txt[256:].startswith(b'BUG040 HRTF TRAP') and len(read_reports(history_fs.files['\\??\\d:\\crash.log'][1])) == 2)
    E.w32(S['OCC_telem_kbc_prev'] + 12, len(fatal_txt)); E.w32(S['OCC_telem_kbc_state'], (st | 4) & ~0x30)
    present(613)
    reports = read_reports(history_fs.files['\\??\\d:\\crash.log'][1])
    check('HRTF relaunch: newest crash slot is fatal report; earlier KBC reports retained',
          [r['seq'] for r in reports] == [3, 2, 1] and reports[0]['body'] == fatal_txt)
    E.mu.mem_write(0x80012000, saved_exports); E.stubs = saved_stubs
    E.call(S['OCC_telem_kbc_unhook'])
    stale = b'\x68' + struct.pack('<I', 0x12345678) + b'\xc3'; E.mu.mem_write(KEX, stale); fresh_image(); present(600)
    check('a stale hook (a push / ret already at KeBugCheckEx): flagged 0x100, nothing patched', E.r32(S['OCC_telem_kbc_state']) & 0x102 == 0x100 and E.mem(KEX, 6) == stale and E.mem(KBC, 6) == ORIG_BC)
    E.mu.mem_write(KEX, ORIG_EX); allow[:] = [0x05000000]; fresh_image(); E.mu.mem_write(KPG + 0x10, b'X'); E.w32(KPG, 0x4B303442); E.w32(KPG + 4, 100); present(600)
    st = E.r32(S['OCC_telem_kbc_state'])
    check('0x06000000 / 0x07000000 refused: the third candidate (0x05000000) used; a bad-CRC record dropped (0x400)',
          E.r32(S['OCC_telem_kbc_prev'] + 24) == 3 and st & 0x401 == 0x401 and not st & 4 and E.r32(KPG) == 0, hex(st))
    E.call(S['OCC_telem_kbc_unhook']); allow[:] = []; fresh_image(); present(600)
    check('no candidate available: 0x200, hooks still in (a stop is reported over the network)', E.r32(S['OCC_telem_kbc_state']) & 0x203 == 0x202)
    E.call(S['OCC_telem_kbc_unhook']); del E.stubs[S['smc_reset_polled']]; E.w32(S['OCC_telem_kbc_mode'], 4)
# task 076 b40d: smc_reset_polled (every flavour's fatal reset): the SMC reset request by polled SMBus, 0xCF9 only as the last resort
if 'smc_reset_polled' in S:
    print('== task 076: polled SMBus SMC reset')
    from unicorn.x86_const import UC_X86_INS_IN, UC_X86_INS_OUT
    io = {'log': [], 'status': 0}
    def _in(uc, port, size, ud):
        if port == 0xC000: return io['status']
        return 0
    def _out(uc, port, size, value, ud):
        io['log'].append((port, value))
        if port == 0xC002 and value == 0x1A: io['status'] = io.get('done', 0)
        if port == 0xCF9: uc.emu_stop()
        if port == 0xC002 and io.get('stop_on_start'): uc.emu_stop()
    h1 = E.mu.hook_add(UC_HOOK_INSN, _in, None, 1, 0, UC_X86_INS_IN); h2 = E.mu.hook_add(UC_HOOK_INSN, _out, None, 1, 0, UC_X86_INS_OUT)
    io.update(done=0x10, stop_on_start=True); E.call(S['smc_reset_polled'])
    check('request: clear status, address 0x20 (SMC write), command 2, data 1 (reset), start 0x1A',
          io['log'] == [(0xC000, 0xFFFF), (0xC004, 0x20), (0xC008, 2), (0xC006, 1), (0xC002, 0x1A)], io['log'])
    io.update(log=[], status=0, done=0x24, stop_on_start=False); E.call(S['smc_reset_polled'])
    check('SMBus error status: falls back to 0xCF9 = 0x0E at once', io['log'][-1] == (0xCF9, 0x0E) and len(io['log']) == 6, io['log'][-2:])
    io.update(log=[], status=0, done=0, stop_on_start=False); E.call(S['smc_reset_polled'])
    check('no answer (bounded status poll): falls back to 0xCF9 = 0x0E', io['log'][-1] == (0xCF9, 0x0E), io['log'][-2:])
    E.mu.hook_del(h1); E.mu.hook_del(h2)
# task 038 (aapick11 on HW 11-07: one pong at boot, then silence while the game ran on): the link survives a run of Presents, every
# ping answered, with SEAM on (g_seam_on; nothing of seam.c may break the agent path)
p0 = E.r32(S['OCC_telem_presents'])
E.mu.mem_write(S['OCC_g_seam_on'], b'\1')
nans = []
for k_ in range(300):
    n1 = len(sent)
    if k_ % 10 == 0: inbox.append((b'HTLMP', PC))
    E.call(S['OCC_telem_net_tick'])
    if k_ % 10 == 0: nans.append(sum(1 for p_, _ in sent[n1:] if p_[4:5] == b'p'))
E.mu.mem_write(S['OCC_g_seam_on'], b'\0')
check('task 038: 300 Presents after boot (SEAM on): all %d pings answered (one pong each), presents counted' % len(nans),
      nans == [1] * 30 and E.r32(S['OCC_telem_presents']) == p0 + 300, nans)
print('ALL OK' if ok_all else 'FAILURES'); sys.exit(0 if ok_all else 1)
