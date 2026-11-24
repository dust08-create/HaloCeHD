#!/usr/bin/env python3
"""emu_trap.py - task 163a (BUG-046 camera-cluster trap, src/dev/trap163.c + 62_telem.asm t163_*), on the build's patched stock code:
the real render_camera_cluster_update 0x531B0, render_visibility_build 0x539C0 and render_portal_flood_root 0x53540 against a
synthetic 1-cluster BSP (ui.map's shape), with bsp3d_point_leaf 0x17A8B0 and render_portal_flood 0x532E0 stubbed (the flood stub
records the cluster it is given: in stock that is the read that faulted at 0x533DA). Checks:
  - release / playtest / ptagent: no t163 symbol, the eight patched sites keep the stock bytes;
  - telem / study: the sites call the stubs; trap off = stock (the BUG-046 state, cluster 11 on a 1-cluster BSP, reaches the flood);
  - writer stubs: the store, every register and EFLAGS kept (flags are live across 0x531E1 and 0x58D87), logged only when armed;
  - armed, normal frames: no capture, no clamp, the same stock state and flood calls as with the trap off (snapshot + compare only);
  - mirror window (0x5DB75) with the mirror cluster: counted, no capture;
  - forced out-of-range cluster (t163_force): caught, clamped to -1, the flood is skipped (stock's camera-outside path: every cluster
    marked visible), T163 breadcrumb, the capture names the forced write (site 7);
  - a cluster no logged writer produced (alias / DMA / other thread) and a BSP pointer change: captured with the 'unlogged' flags;
  - a map load inside render_windows: captured; t0d_rw's armed path brackets render_windows with t163_inr, stack intact;
  - the Present tick writes one D:\\debug.log report (fx_log_write stubbed) with the NOTE line, rate-limited.
usage: emu_trap.py build.xbe build.map"""
import sys, os, struct, re
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
exec(open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split('E = Emu(sys.argv[1]')[0])
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
for _l in open(os.path.splitext(sys.argv[2])[0] + '.syms'):
    _m = re.match(r'(OCC_\w+) equ 0x([0-9a-f]+)', _l)
    if _m and _m.group(1) not in S: S[_m.group(1)] = int(_m.group(2), 16)
mu = E.mu; w = E.w32; r = E.r32
fails = []
def check(name, ok, info=''):
    print('  %-100s %s %s' % (name, 'OK' if ok else 'FAIL', '' if ok else info))
    if not ok: fails.append(name)
    return ok

D, _H, SECS = parse(sys.argv[1])
def stock(a, n):
    for x in SECS:
        if x['va'] <= a < x['va'] + x['rs']: return D[x['ra'] + a - x['va']:x['ra'] + a - x['va'] + n]
SITES = [(0x5D9A8, 5, 't163_ccu'), (0x5D4AB, 5, 't163_vis'), (0x531E1, 10, 't163_w1'), (0x53210, 5, 't163_w2'),
         (0x5DB5F, 5, 't163_w3'), (0x5DB7F, 6, 't163_w4'), (0x58D87, 5, 't163_w5'), (0x58492, 6, 't163_w6')]
E.call(S['apply_static_patches'])
check('static patch table applied without mismatches', r(S['static_patch_mismatches']) == 0, r(S['static_patch_mismatches']))
if 'OCC_t163_on' not in S:
    print('== no trap in this build (release / playtest / ptagent)')
    check('no t163 symbol (C or asm)', not any(k.startswith(('OCC_t163', 't163_')) or k == 's_bct163' for k in S))
    bad = [hex(a) for a, n, _ in SITES if E.mem(a, n) != stock(a, n)]
    check('the eight trap sites keep the stock bytes', not bad, bad)
    print('ALL OK' if not fails else 'FAILURES'); sys.exit(0)

print('== patch sites')
def target(a): return a + 5 + struct.unpack('<i', E.mem(a + 1, 4))[0]
bad = [(hex(a), hex(target(a))) for a, n, lab in SITES if E.mem(a, 1) != b'\xe8' or target(a) != S[lab] or E.mem(a + 5, n - 5) != b'\x90' * (n - 5)]
check('all eight sites: CALL to their t163 stub (+ NOPs)', not bad, bad)

# ---- synthetic world: ui.map-like BSP (1 cluster, 1 leaf), a 12-cluster BSP for the switch case ----
UI, B12 = 0x80A00000, 0x80A40000
def mkbsp(b, nclu):
    mu.mem_write(b, b'\0' * 0x8000)
    w(b + 0xB4, b + 0x1000); w(b + 0xE0, 1); w(b + 0xE4, b + 0x2000); mu.mem_write(b + 0x2000 + 8, struct.pack('<h', 0))   # leaf 0 -> cluster 0
    w(b + 0xF8, 1); w(b + 0x134, nclu); w(b + 0x138, b + 0x3000); w(b + 0x14C, b + 0x6000)
    for i in range(nclu): mu.mem_write(b + 0x3000 + 0x68 * i, struct.pack('<h', -1))                            # no sky
mkbsp(UI, 1); mkbsp(B12, 12)
w(0x39BE5C, 0x80A80000); mu.mem_write(0x80A80000, b'\0' * 0x40)
w(0x39BE58, UI); mu.mem_write(0x39CC15, b'\0')                     # structures_use_pvs_for_vs off (the default)
LEAF = [0]
E.stubs[0x17A8B0] = ('bsp3d_point_leaf', 0, lambda a: LEAF[0])
FLOOD = []
E.stubs[0x532E0] = ('render_portal_flood', 0, lambda a: FLOOD.append(mu.reg_read(UC_X86_REG_ECX)) or 0)
E.stubs[0x5B9A0] = ('frustum', 0, None)
for t, nm in ((0x52E10, 'vis_52e10'), (0x537E0, 'vis_537e0')): E.stubs[t] = (nm, 1, None)   # stdcall(bsp)
VALID = {}                                                          # MmIsAddressValid (tl_readable): every page but the listed ones
E.kx(174, 'MmIsAddressValid', 1, lambda a: 0 if (a[0] & ~0xFFF) in VALID else 1)
LOGS = []
def fxlog(a):
    sp = mu.reg_read(UC_X86_REG_ESP); path, buf, n = r(sp + 4), r(sp + 8), r(sp + 12)
    LOGS.append((E.mem(path, 40).split(b'\0')[0], E.mem(buf, n).decode('latin1'))); return 1
E.stubs[S['OCC_fx_log_write']] = ('fx_log_write', 0, fxlog)
CRASHBUF = 0x80B00000; mu.mem_write(CRASHBUF, b'\0' * 0x4000)
w(0x80B10000, CRASHBUF); w(S['OCC_tl_src'] + 92, 0x80B10000)       # tl_src.crash_buf -> g_crash_buf
mu.mem_write(0x80B10100, b'v2.16-emu\0'); w(S['OCC_tl_src'] + 72, 0x80B10100)   # tl_src.tag
w(S['OCC_fx_busy'], 0)

FRAME = 0x80B20000
def run(start, until, **regs):
    for k, v in regs.items(): mu.reg_write(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k.upper()), v)
    mu.reg_write(UC_X86_REG_ESP, 0x50E000)
    h = mu.hook_add(UC_HOOK_CODE, lambda uc, a, sz, ud: uc.emu_stop(), begin=until, end=until)   # (until alone misses cached blocks)
    try: mu.emu_start(start, until, count=2_000_000)
    finally: mu.hook_del(h)
    assert mu.reg_read(UC_X86_REG_EIP) == until, hex(mu.reg_read(UC_X86_REG_EIP))
def ccu(): run(0x5D9A8, 0x5D9AD, edx=0x80A90000, ebx=0)           # render_player_window: CALL 0x531B0
def window(caller=0x5DBAC):                                         # render_window: CALL 0x539C0 (ebp = its frame)
    mu.mem_write(FRAME, b'\0' * 16); w(FRAME + 4, caller); run(0x5D4AB, 0x5D4B0, ebp=FRAME)
def cl(): return struct.unpack('<i', E.mem(0x2FEDC4, 4))[0]
def st(): return struct.unpack('<16I', E.mem(S['OCC_t163_st'], 64))
ST = dict(win=0, snaps=1, caps=2, oor=3, bspch=4, clch=5, mirror=6, clamp=7, nosnap=8, wlogs=9, loads=10, loadinr=11, logs=12, logskip=13, renders=14, forced=15)
def stock_state(): return (E.mem(0x2FED70, 0x80), E.mem(0x30BE0C, 8), E.mem(0x2D2BA0, 8), list(FLOOD))
def arm(v): w(S['OCC_t163_on'], v)
def newframe(): w(S['OCC_t163_snap'], 0)                            # (t163_rw clears it at every armed render_windows)

print('== trap off = stock')
arm(0); del FLOOD[:]
ccu(); window()
check('normal frame: cluster 0, the flood walks cluster 0, nothing counted / logged', cl() == 0 and FLOOD == [0] and not any(st()), (cl(), FLOOD, st()))
off_state = stock_state()
del FLOOD[:]; w(0x2FEDC4, 11); window()
check('BUG-046 state (cluster 11, 1-cluster BSP) with the trap off: the flood is called with 11 (the read that faulted)', FLOOD == [11], FLOOD)

print('== writer stubs: store, registers, EFLAGS')
def writer(a, n, reg, val, ok_flags=(0x246, 0x202, 0xA83)):
    res = []
    for fl in ok_flags:
        regs = dict(eax=0x11111111, ebx=0x22222222, ecx=0x33333333, edx=0x44444444, esi=0x55555555, edi=0x66666666, ebp=0x77777777)
        regs[reg] = val
        mu.reg_write(UC_X86_REG_EFLAGS, fl); run(a, a + n, **regs)
        got = {k: mu.reg_read(getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_' + k.upper())) for k in regs}
        res.append(got == regs and mu.reg_read(UC_X86_REG_EFLAGS) & 0xCD5 == fl & 0xCD5 and mu.reg_read(UC_X86_REG_ESP) == 0x50E000)
    return all(res)
w0 = st()[ST['wlogs']]
ok = (writer(0x531E1, 10, 'eax', 5) and cl() == -1 and writer(0x53210, 5, 'eax', 3) and cl() == 3 and writer(0x5DB5F, 5, 'eax', 4) and cl() == 4
      and writer(0x5DB7F, 6, 'edx', 0) and cl() == 0 and writer(0x58D87, 5, 'eax', B12) and r(0x39BE58) == B12
      and writer(0x58492, 6, 'ebx', UI) and r(0x39BE58) == UI)
check('six writer stubs: the stock store, every register / EFLAGS / ESP kept (three flag patterns)', ok)
check('trap off: no writer logged', st()[ST['wlogs']] == w0)

print('== armed, normal frames: no capture, stock state unchanged')
arm(1); newframe(); del FLOOD[:]
ccu(); window()
s = st()
check('snapshot 1, window 1, no capture / clamp; cluster 0 walked', s[ST['snaps']] == 1 and s[ST['win']] == 1 and s[ST['caps']] == 0 and s[ST['clamp']] == 0 and FLOOD == [0], s)
check('the same stock state and flood calls as with the trap off', stock_state() == off_state)
snap = struct.unpack('<8I', E.mem(S['OCC_t163_snap'], 32))
check('snapshot: valid, BSP before = after = the ui BSP, cluster 0, count 1', snap[0] == 1 and snap[3] == snap[4] == UI and snap[5] == 0 and snap[6] == 1, [hex(x) for x in snap])
wl = struct.unpack('<32I', E.mem(S['OCC_t163_wlast'], 128))
check('0x531B0 logged both writes: site 1 = -1, site 2 = 0', wl[4] == 0xFFFFFFFF and wl[8] == 0 and wl[11] > wl[7] > 0, wl[:12])
for i in range(3): newframe(); ccu(); window()
check('3 more frames: still no capture', st()[ST['caps']] == 0)

print('== mirror window')
m0 = st()[ST['mirror']]
w(0x39BE58, B12); newframe(); ccu(); run(0x5DB5F, 0x5DB64, eax=5); del FLOOD[:]; window(0x5DB7A)   # (a mirror cluster needs > 1 cluster)
check('mirror window with the mirror cluster 5: counted as mirror, no capture, flood walks 5', st()[ST['mirror']] == m0 + 1 and st()[ST['caps']] == 0 and FLOOD == [5], (st(), FLOOD))
run(0x5DB7F, 0x5DB85, edx=0); del FLOOD[:]; window()
check('main window after the restore (0x5DB7F): no capture', st()[ST['caps']] == 0 and FLOOD == [0])
w(0x39BE58, UI)

print('== forced out-of-range cluster: caught, clamped, the frame survives')
newframe(); ccu(); del FLOOD[:]
bc0 = r(S['g_bc_next']); w(S['OCC_t163_force'], 1); w(S['OCC_t163_force_cl'], 11)
mu.mem_write(0x2FEDCC, b'\0' * 4)
window()
s = st(); c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'], 4 * 48))
check('capture: kind OOR | CLUSTER_CHANGED, forced 1, clamped 1', s[ST['caps']] == 1 and c[1] == 5 and s[ST['forced']] == 1 and s[ST['clamp']] == 1, (s, hex(c[1])))
check('the flood was skipped (stock camera-outside path) and [0x2FEDC4] = -1', FLOOD == [] and cl() == -1, (FLOOD, cl()))
check('0x539C0 marked every cluster visible (0x2FEDCC row = 0xFF)', E.mem(0x2FEDCC, 4) == b'\xff' * 4, E.mem(0x2FEDCC, 4).hex())
check('capture values: magic T163, main caller, cluster 11, count 1, bsp = ui, snapshot cluster 0, clamped',
      c[0] == 0x33363154 and c[6] == 0x5DBAC and c[16] == 11 and c[17] == 1 and c[15] == UI and c[13] == 0 and c[18] == 1, [hex(x) for x in c[:20]])
check('the newest cluster write is site 7 (forced) with 11: not flagged unlogged', c[20] == 7 and c[21] == 11 and c[19] & 1 == 0, c[19:22])
check('stack dump starts at the call site (return 0x5D4B0)', c[32] == 0x5D4B0, hex(c[32]))
e = E.mem(S['g_bc'] + 16 * (bc0 & 31), 16); bc = struct.unpack('<4I', e)
check('T163 breadcrumb in the crash-log ring: kind 5, cluster -1 after the guard', r(S['g_bc_next']) == bc0 + 1 and bc[1] == 10 and bc[2] == 5 and bc[3] == 0xFFFFFFFF, bc)
del FLOOD[:]; newframe(); ccu(); window()
check('next frame: normal again (cluster 0 walked, no new capture)', FLOOD == [0] and st()[ST['caps']] == 1)

print('== unlogged cluster write (alias / DMA / other thread) and a BSP switch mid-frame')
newframe(); ccu(); w(0x2FEDC4, 11); del FLOOD[:]; window()
c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'] + 4 * 48, 4 * 48))
check('captured OOR | CLUSTER_CHANGED, clamped, flood skipped', c[1] == 5 and c[18] == 1 and FLOOD == [] and cl() == -1, hex(c[1]))
check('unlogged flag bit 0: the value 11 is not the newest logged writer\'s (site 2 wrote 0)', c[19] & 1 == 1 and c[20] == 2 and c[21] == 0, c[19:22])
newframe(); ccu(); w(0x39BE58, B12); del FLOOD[:]; window()
c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'] + 2 * 4 * 48, 4 * 48))
check('BSP pointer changed after the snapshot, no BSP write logged: BSP_CHANGED, clamped (0 -> -1), unlogged bits 1 + 3', c[1] == 2 and c[18] == 1 and c[19] & 0xA == 0xA and cl() == -1, (hex(c[1]), c[18], c[19]))
run(0x58D87, 0x58D8C, eax=B12); newframe(); ccu(); w(0x39BE58, UI); window()
c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'] + 3 * 4 * 48, 4 * 48))
check('BSP set back by an unlogged write after a logged switch (site 5 = B12): unlogged bit 1, site 5 named', c[1] == 2 and c[19] & 2 == 2 and c[24] == 5 and c[25] == B12, (hex(c[1]), c[19], c[24]))
w(0x39BE58, UI)
VALID[B12] = 1; newframe(); ccu(); w(0x39BE58, B12); window(); del VALID[B12]
c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'] + 4 * 4 * 48, 4 * 48))
check('an unreadable BSP header: BSP_UNREADABLE | BSP_CHANGED, count 0xFFFFFFFF, no clamp (nothing to clamp)', c[1] == 0xA and c[17] == 0xFFFFFFFF and c[18] == 0, (hex(c[1]), hex(c[17])))
w(0x39BE58, UI)

print('== loads and the in-render flag')
l0 = st()[ST['loads']]; cap0 = st()[ST['caps']]
E.call(S['OCC_t163_load'], args=(1,))
check('map load outside render: counted, no capture', st()[ST['loads']] == l0 + 1 and st()[ST['caps']] == cap0)
w(S['OCC_t163_inr'], 1); E.call(S['OCC_t163_load'], args=(2,)); w(S['OCC_t163_inr'], 0)
c = struct.unpack('<48I', E.mem(S['OCC_t163_cap'] + 5 * 4 * 48, 4 * 48))
check('BSP switch while t163_inr: LOAD_IN_RENDER capture (reason 2)', st()[ST['loadinr']] == 1 and c[1] == 0x210 and c[7] == 1, hex(c[1]))
RW = []
E.stubs[0x5DBC0] = ('render_windows', 6, lambda a: RW.append((r(S['OCC_t163_inr']), r(S['OCC_t163_snap']), a)) or 0x1234)
w(S['OCC_t163_snap'], 1); r0 = st()[ST['renders']]
E.call(S['t0d_rw'], args=(0x2E3A40, 2, 0, 0, 0x11, 0x22))
check('t0d_rw armed: render_windows inside t163_inr = 1 with the snapshot cleared, 6 args, back with inr 0, eax kept',
      RW == [(1, 0, (0x2E3A40, 2, 0, 0, 0x11, 0x22))] and r(S['OCC_t163_inr']) == 0 and mu.reg_read(UC_X86_REG_EAX) == 0x1234 and st()[ST['renders']] == r0 + 1, RW)
arm(0); del RW[:]; E.call(S['t0d_rw'], args=(0x2E3A40, 2, 0, 0, 0x11, 0x22))
check('t0d_rw off: render_windows reached by the plain tail jump, no renders counted', len(RW) == 1 and RW[0][0] == 0 and st()[ST['renders']] == r0 + 1)

print('== the Present tick: D:\\debug.log report')
arm(1); w(S['OCC_telem_presents'], 1000); del LOGS[:]
E.call(S['OCC_t163_tick'])
txt = LOGS[0][1] if LOGS else ''
check('one report to \\??\\D:\\debug.log', len(LOGS) == 1 and LOGS[0][0] == b'\\??\\D:\\debug.log', [l[0] for l in LOGS])
check('report: header + build tag, five captures, the kinds, the NOTE line, writers, rings',
      txt.startswith('BUG-046 TRAP (task 163a) build v2.16-emu') and txt.count('capture 0000000') == 6 and 'OOR' in txt and 'LOAD_IN_RENDER' in txt
      and 'NOTE: the cluster value is not the newest logged writer' in txt and 'write ring' in txt and 'load ring' in txt, txt[:300])
check('report fits the debug.log slot (< 0x4000 - 128)', len(txt) < 0x4000 - 128, len(txt))
E.call(S['OCC_t163_tick'])
check('nothing new: no second report', len(LOGS) == 1)
w(S['OCC_t163_force'], 1); newframe(); ccu(); window(); w(S['OCC_telem_presents'], 1030); E.call(S['OCC_t163_tick'])
check('a new capture 30 Presents later: held (rate limit 60)', len(LOGS) == 1)
w(S['OCC_telem_presents'], 1061); E.call(S['OCC_t163_tick'])
check('61 Presents later: written, only the new capture', len(LOGS) == 2 and LOGS[1][1].count('capture 0000000') == 1)
w(S['OCC_t163_logmax'], 2); w(S['OCC_t163_force'], 1); newframe(); ccu(); window(); w(S['OCC_telem_presents'], 1200); E.call(S['OCC_t163_tick'])
check('t163_logmax reached: skipped and counted', len(LOGS) == 2 and st()[ST['logskip']] == 1)

print('== tools/hw.py trap status decodes this build\'s layout')
import hw
dec = hw.trap_decode(lambda sym, n: struct.unpack('<%dI' % n, E.mem(S['OCC_' + sym], 4 * n)))
c0 = dec['captures'][0] if dec['captures'] else {}
check('st names match the C enum (captures / forced / renders), %d captures, 8 kept' % dec['captures_total'],
      dec['st']['captures'] == st()[ST['caps']] and dec['st']['forced'] == st()[ST['forced']] and dec['st']['armed_renders'] == st()[ST['renders']]
      and dec['captures_total'] == r(S['OCC_t163_ci']) and len(dec['captures']) == 8, dec['st'])
last = dec['captures'][-1]
check('newest capture decoded: forced OOR in the main window, cluster 11, clamped, site "forced"',
      last['kinds'] == ['OOR', 'CLUSTER_CHANGED'] and last['caller'] == 'main window' and last['cluster'] == 11 and last['clamped'] == 1
      and last['cl_site'].startswith('forced') and last['magic'] == '0x33363154', last)
un = [d for d in dec['captures'] if any('alias / DMA' in x for x in d['notes'])]
check('the unlogged-write captures carry the alias / DMA / other-thread note', len(un) >= 2, [d['n'] for d in un])
check('load ring decoded (map load, bsp switch in render)', any(l['reason'] == 'bsp switch' and l['in_render'] == 1 for l in dec['loads']), dec['loads'])
print('ALL OK' if not fails else 'FAILURES')
sys.exit(1 if fails else 0)
