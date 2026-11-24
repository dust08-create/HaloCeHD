#!/usr/bin/env python3
"""emu_d3d_rt.py - gov8e: run D3D's own SetRenderTarget (Halo's statically linked D3D, 0x1812C0) around hy_direct /
hy_direct_end in unicorn with a fabricated device: the swap-chain front used as a render target must never be
destroyed (0x184870) and its reference counts must come back balanced. (HW 10-23 telem26: hard lock - D3D released
the front to 0 and freed the frame buffer.) GPU-side helpers (push buffer, state save / copy quad) are stubs.
usage: emu_d3d_rt.py build.xbe build.map"""
import sys, os, struct
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
_sy = os.path.splitext(sys.argv[2])[0] + '.syms'                      # the build's C symbols (OCC_*)
if os.path.exists(_sy):
    for _l in open(_sy):
        _q = _l.split()
        if len(_q) == 3 and _q[1] == 'equ': S.setdefault(_q[0], int(_q[2], 16))
fails = []
def check(name, ok, info=''):
    print('  %-70s %s %s' % (name, 'OK' if ok else 'FAIL', info))
    if not ok: fails.append(name)
# task 042 P2a, every flavour: real boot patch records + the ABI around an adversarial C callee.
# emu_gpu runs the actual builder on release / telem; this small check also runs on study / playtest / ptagent.
LH = Emu(sys.argv[1], sys.argv[2])
LH.kx(181, 'MmQueryStatistics', 1)   # task 098: telem's FR_LOAD in the stub reads memory statistics (fr_load -> kx_export)
check('P2a retail hook site bytes = RE', LH.mem(0x58DB0, 5) == bytes.fromhex('a2bf362e00'))
LH.call(LH.S['apply_static_patches'])
check('P2a all-flavour hook patch = CALL seam_bsp_stub',
      LH.mem(0x58DB0, 5) == b'\xe8' + struct.pack('<i', S['seam_bsp_stub'] - 0x58DB5))
# Clobber integer / SIMD / x87 / flags in the C callee. The stub must isolate all of it.
LH.mu.mem_write(S['OCC_seam_bsp_loaded'], bytes.fromhex('b800000000b9000000000f57c0d9ee31d2f9c3'))
lhregs = [UC_X86_REG_EAX, UC_X86_REG_EBX, UC_X86_REG_ECX, UC_X86_REG_EDX, UC_X86_REG_ESI, UC_X86_REG_EDI, UC_X86_REG_EBP]
lhfp = [UC_X86_REG_FPCW, UC_X86_REG_FPSW, UC_X86_REG_FPTAG] + [getattr(sys.modules['unicorn.x86_const'], 'UC_X86_REG_FP%d' % j) for j in range(8)]
for on in (0, 1):
    LH.mu.mem_write(S['OCC_g_seam_on'], bytes([on])); LH.mu.mem_write(S['OCC_g_seam_menu'], bytes([on]))   # task 098: the stub gates on g_seam_menu since task 056
    for j, reg in enumerate(lhregs): LH.mu.reg_write(reg, 0x123456A5 + j)
    LH.mu.reg_write(UC_X86_REG_FPCW, 0x077F); LH.mu.reg_write(UC_X86_REG_FPSW, 0x3000); LH.mu.reg_write(UC_X86_REG_FPTAG, 0x0FFF)
    for j in range(8):
        LH.mu.reg_write(lhfp[3 + j], (0x9000000000000000 + j, 0x3FFF))
        LH.mu.reg_write(UC_X86_REG_XMM0 + j, (j + 1) * 0x123456789ABCDEF0123456789ABCDEF)
    LH.mu.reg_write(UC_X86_REG_EFLAGS, 0xED7)
    snap = lambda: [LH.mu.reg_read(reg) for reg in lhregs + lhfp + [UC_X86_REG_XMM0 + j for j in range(8)] + [UC_X86_REG_EFLAGS]]
    cpu = snap(); entered = []
    ht = LH.mu.hook_add(UC_HOOK_CODE, lambda uc, ad, sz, ud: entered.append(ad), begin=S['OCC_seam_bsp_loaded'], end=S['OCC_seam_bsp_loaded'])
    LH.call(S['seam_bsp_stub']); LH.mu.hook_del(ht)
    check('P2a stub on %d: AL store, registers / EFLAGS / x87 / XMM preserved; C iff on' % on,
          LH.mem(0x2E36BF, 1) == b'\xa5' and cpu == snap() and len(entered) == on and LH.mu.reg_read(UC_X86_REG_ESP) == 0x50F000)

DEV = 0x18F800
E.w32(0x192390, DEV)
PB = 0x80100000
def startpush(a): return PB
for addr, nm, n, fn in ((0x188660, 'StartPush', 1, startpush), (0x189780, 'x189780', 2, None), (0x182AD0, 'x182ad0', 0, None),
                        (0x182B30, 'x182b30', 0, None), (0x183DB0, 'x183db0', 0, None)):
    E.stubs[addr] = (nm, n, fn)
destroyed = []
E.stubs[0x184870] = ('DESTROY', 1, lambda a: destroyed.append(a[0]) or 0)
def surf(at, data, w=1280, h=720, refs=0, d0=None):
    # HW 10-23 (menu, 720p 2xQ): back buffer / depth dword0 0x010D0001 (1 external + 1 internal ref, type 0x50000),
    # fronts 0x01050001 (1 external ref)
    E.w32(at + 0, d0 if d0 is not None else refs)
    E.w32(at + 4, data); E.w32(at + 8, 0); E.w32(at + 0xC, 0); E.w32(at + 0x10, (0x1400 // 64 - 1) << 24 | (h - 1) << 12 | (w - 1)); E.w32(at + 0x14, 0)
BB, F0, F1, Z = DEV + 0x2150, DEV + 0x2168, DEV + 0x2180, DEV + 0x219C
surf(BB, 0x5520000, d0=0x010D0001); surf(F0, 0x5600000, d0=0x01050001); surf(F1, 0x5700000, d0=0x01050001); surf(Z, 0x58a4000, d0=0x010D0001)
E.w32(DEV + 0x40C, BB); E.w32(DEV + 0x410, Z); E.w32(DEV + 0x214C, 3); E.w32(DEV + 0x2B64, 0)
E.w32(DEV, PB); E.w32(DEV + 4, PB + 0x10000)
print('== gov8e hy_direct / hy_direct_end')
E.w32(S['g_pp'] + 0x10, 0x2011); E.w32(0x18F598, 0x2011); E.w32(S['g_bbscale_x'], 0x3F266666); E.w32(S['g_bbscale_y'], 0x3F266666)
E.w32(0x2E35A4, BB); E.w32(0x2E35A8, Z)
w0 = [E.r32(x) for x in (BB, F0, F1, Z)]
E.mu.mem_write(S['g_hy_direct'], b'\x07'); E.call(S['hy_direct'])
check('hy_direct: render target = the front Present flips to next (0x2180 with triple buffering), no depth',
      E.r32(DEV + 0x40C) == F1 and E.r32(DEV + 0x410) == 0 and E.r32(0x2E35A4) == F1 and E.r32(0x2E35A8) == 0, (hex(E.r32(DEV + 0x40C)), hex(E.r32(DEV + 0x410))))
E.call(0x1812C0, args=(E.r32(0x2E35A4), E.r32(0x2E35A8)))          # Halo's rasterizer_set_target(screen) during the HUD
E.call(S['hy_direct_end'])
w1 = [E.r32(x) for x in (BB, F0, F1, Z)]
check('hy_direct_end: back buffer + depth restored, Halo pointers restored', E.r32(DEV + 0x40C) == BB and E.r32(DEV + 0x410) == Z and E.r32(0x2E35A4) == BB and E.r32(0x2E35A8) == Z)
check('no surface destroyed', not destroyed, [hex(x) for x in destroyed])
check('reference counts balanced (BB, F0, F1, Z)', w0 == w1, ([hex(x) for x in w0], [hex(x) for x in w1]))
check('Present copy quad armed to be empty', E.r32(S['g_hd_skip']) == 1)

# BUG-028/032: execute the retail screen-texture consumers and SetRenderTarget,
# then the mod's real Present hook. Only the flip itself is modelled (three
# colour Data pointers rotate); GPU pixels / visibility report results are not.
print('== BUG-028/032 direct RTT: parity aliases, scene depth, upscale and flip')
RT = Emu(sys.argv[1], sys.argv[2]); TS = RT.S
for name, val in S.items(): TS.setdefault(name, val)
RT.call(TS['apply_static_patches'])
RT.w32(0x192390, DEV)
TMP = TS['g_hy_surf']; ALIASES = (0x80201000, 0x80201100)
for p, data, refs in ((BB, 0x3000000, 0x010D0001), (F0, 0x3400000, 0x01050001),
                       (F1, 0x3800000, 0x01050001), (Z, 0x3C00000, 0x010D0001),
                       (TMP, 0x4000000, 0x01050100)):
    RT.mu.mem_write(p, struct.pack('<6I', refs, data, 0, 0x1122A, 0x4F2CF4FF, 0))
for i, p in enumerate(ALIASES):
    RT.w32(0x2E359C + 4*i, p)
    RT.mu.mem_write(p, struct.pack('<6I', 0x40001, RT.r32(BB + 4), 0, 0x11229, 0x4F2CF4FF, 0))
RT.w32(0x2E35DC, 0x80201200)                    # retail texture selector's format shadow
RT.w32(0x2E35A4, BB); RT.w32(0x2E35A8, Z)
RT.w32(DEV + 0x40C, BB); RT.w32(DEV + 0x410, Z)
RT.w32(DEV, PB); RT.w32(DEV + 4, PB + 0x10000)
RT.w32(DEV + 0x214C, 3)
RT.w32(0x2FAD20, 0x80201300); RT.mu.mem_write(0x80201324, b'\x01\x00')
RT.w32(TS['g_hy_va'], 0x84000000)
RT.w32(TS['g_resolve_va'], 0); RT.w32(TS['g_resolve_surf'] + 4, 0)
RT.mu.mem_write(TS['g_hy_rtt'], b'\x01')
RT.mu.mem_write(TS['g_hy_direct'], b'\x00')
for addr, n in ((0x188660, 1), (0x189780, 2), (0x182AD0, 0), (0x182B30, 0), (0x183DB0, 0)):
    RT.stubs[addr] = ('push helper', n, lambda a: PB)
rt_destroyed = []
RT.stubs[0x184870] = ('DESTROY', 1, lambda a: rt_destroyed.append(a[0]) or 0)
RT.stubs[TS['OCC_hy_zoomed']] = ('zoomed', 0, lambda a: 0)
RT.stubs[0x1817F0] = ('viewport', 1, None)
RT.stubs[0x184E50] = ('save', 1, None)
RT.stubs[0x184FE0] = ('restore', 1, None)
# VSK macros are independently exercised by emu_gpu. These C helpers are cdecl.
for name in ('OCC_gpu_vs_keep', 'OCC_gpu_vs_fix'):
    RT.stubs[TS[name]] = (name, 0, None)
copies = []
RT.stubs[0x184D80] = ('copy setup', 4, lambda a: copies.append((a[1], a[2])) or 0)
RT.stubs[0x185100] = ('copy quad', 4, lambda a: a[0])
bound_tex = []
RT.stubs[0x181950] = ('texture', 2, lambda a: bound_tex.append((a[0], a[1], RT.r32(a[1] + 4))) or 0)
# Stop after each consumer's first screen bind, leaving the retail selector
# intact (including frame parity and its lazy Data fill).
def stop_consumer(uc, addr, size, ud): uc.emu_stop()
for addr in (0x7D23E, 0x719C2):
    RT.mu.hook_add(UC_HOOK_CODE, stop_consumer, begin=addr, end=addr)
RT.mu.mem_write(0x2E3591, b'\x01')             # camo framebuffer downsample enabled
RT.w32(0x2FC6C0, 0)
# Flare proxy projection: a visible 64x64 rectangle, depth 0.5. Run the
# retail query body through Begin/EndVisibilityTest against the bound Z.
def project(a):
    RT.mu.mem_write(a[1], struct.pack('<3f', 100, 100, 0.5))
    RT.mu.mem_write(a[2], struct.pack('<2f', 32, 32))
    return 1
RT.stubs[0x637A0] = ('project flare', 3, project)
query_targets = []
RT.stubs[0x181C00] = ('BeginVis', 0, lambda a: query_targets.append((RT.r32(DEV + 0x40C), RT.r32(DEV + 0x410))) or 0)
RT.stubs[0x181C30] = ('EndVis', 1, None)
for addr, n in ((0x1846C0, 1), (0x184580, 5), (0x184700, 0)):
    RT.stubs[addr] = ('flare draw', n, None)
# Keep Present ordering real, including hybrid_end and sync_screen_alias.
for name in ('gpu_mark', 'dbg_overlay_late', 'ovl_gmark', 'late_upscale', 'vsync_apply', 'pp_gmark',
             'gpu_frame', 'tsc_calibrate', 'dyn_tick', 'loading_override_present', 'dbg_present_tick', 't0d_pr'):
    if name in TS: RT.stubs[TS[name]] = (name, 0, None)
flips = []
def flip(a):
    flips.append((RT.r32(0x2E35A4), RT.r32(0x2E35A8), RT.mem(TS['g_rtt_on'], 1)[0],
                  [RT.r32(p + 4) for p in ALIASES]))
    data = [RT.r32(p + 4) for p in (BB, F0, F1)]
    for p, v in zip((BB, F0, F1), data[1:] + data[:1]): RT.w32(p + 4, v)
    return 0
RT.stubs[0x185670] = ('Present / triple flip', 4, flip)
RT.w32(TS['g_res_pending'], -1)
initial_refs = [RT.r32(p) for p in (BB, F0, F1, Z, TMP)]
for mode, mn in ((6, 'DYN'), (2, '480W')):
    for frame in range(3):
        # DYN also changes internal size between frames, without reallocating Z.
        w, h = ((832, 468), (768, 432), (896, 504))[frame] if mode == 6 else (854, 480)
        RT.w32(TS['res_mode_dyn'] + 20, w); RT.w32(TS['res_mode_dyn'] + 24, h)
        RT.w32(TS['g_res_cur'], mode); RT.call(TS['res_compute'], eax=mode)
        RT.w32(0x1F8C70, frame)
        # The previous Present prepared this parity's back-buffer alias.
        alias = ALIASES[frame & 1]
        saved = RT.r32(alias + 4); other = RT.mem(ALIASES[(frame & 1) ^ 1], 24)
        saved_aliases = [RT.r32(p + 4) for p in ALIASES]
        temp_size = RT.r32(TMP + 0x10)
        RT.mu.mem_write(0x2FC6F4, struct.pack('<4H', 0, 0, h, w))
        RT.mu.mem_write(0x2FEBBC, struct.pack('<8H', 0, 0, h, w, 0, 0, h, w))
        RT.call(TS['hy_rtt_begin'])
        RT.call(TS['hy_rtt_begin'])                    # nested begin must not overwrite the saved alias
        RT.mu.reg_write(UC_X86_REG_EDI, 0)
        RT.call(0x7E8A0, eax=1, args=(0, 0, 0))      # real window / screen target binding
        targets = (RT.r32(0x2E35A4), RT.r32(0x2E35A8), RT.r32(DEV + 0x40C), RT.r32(DEV + 0x410))
        check('%s f%d: scene colour=temp, Z=scene depth (Halo and D3D)' % (mn, frame), targets == (TMP, Z, TMP, Z), targets)
        check('%s f%d: temp clip W/H, colour/depth pitch and origin match' % (mn, frame),
              RT.r32(TMP + 0x10) == (0x4F000000 | (h-1)<<12 | (w-1)) and
              RT.r32(Z + 0x10) == 0x4F2CF4FF and RT.r32(Z + 4) == 0x3C00000)
        for consumer, entry in (('camo', 0x7D220), ('sun mask', 0x719B0)):
            bound_tex.clear(); RT.call(entry)
            check('%s f%d: retail %s samples this frame temp' % (mn, frame, consumer),
                  bound_tex == [(0, alias, RT.r32(TMP + 4))], bound_tex)
        query_targets.clear(); RT.call(0x63C00, args=(0x80201400, 0x3F800000, 7))
        check('%s f%d: retail flare query tests scene Z' % (mn, frame), query_targets == [(TMP, Z)], query_targets)
        copies.clear()
        if frame != 1:                              # middle frame: no HUD, fallback before Present
            RT.call(TS['hybrid_begin'])
            check('%s f%d: RTT end restores selected alias Data, leaves other parity alone' % (mn, frame),
                  RT.r32(alias + 4) == saved and RT.mem(ALIASES[(frame & 1) ^ 1], 24) == other)
        nf = len(flips); RT.call(TS['present_hook'], args=(0, 0, 0, 0))
        check('%s f%d: only stretch (temp -> BB); targets restored before flip' % (mn, frame),
              copies == [(BB, TMP)] and flips[nf:] == [(BB, Z, 0, saved_aliases)] and RT.r32(TMP + 0x10) == temp_size, copies)
        check('%s f%d: post-flip next parity names rotated BB; Z unchanged' % (mn, frame),
              RT.r32(ALIASES[(frame + 1) & 1] + 4) == RT.r32(BB + 4) and RT.r32(0x2E35A8) == Z and
              RT.r32(DEV + 0x410) == Z and RT.r32(0x2E35A4) == BB)
    # Last frame was even: prepare even alias again for the next mode's f0.
    RT.w32(ALIASES[0] + 4, RT.r32(BB + 4))
check('RTT: balanced references across six frames; no surface destroyed',
      [RT.r32(p) for p in (BB, F0, F1, Z, TMP)] == initial_refs and not rt_destroyed, rt_destroyed)
# A zoomed frame immediately after RTT must use the back buffer and keep the
# two-pass fallback. MSAA, split screen, max size and the A/B switch still gate RTT.
RT.call(TS['res_compute'], eax=2)
for gate in ('zoom', 'MSAA', 'split', 'max', 'disabled'):
    RT.stubs[TS['OCC_hy_zoomed']] = ('zoomed', 0, lambda a: int(gate == 'zoom'))
    RT.w32(TS['g_resolve_va'], int(gate == 'MSAA'))
    RT.mu.mem_write(0x80201324, struct.pack('<H', 2 if gate == 'split' else 1))
    RT.w32(TS['g_res_W'], 1280 if gate == 'max' else 854)
    RT.w32(TS['g_res_H'], 720 if gate == 'max' else 480)
    RT.mu.mem_write(TS['g_hy_rtt'], bytes([int(gate != 'disabled')]))
    before = (RT.r32(0x2E35A4), RT.r32(0x2E35A8), [RT.r32(p + 4) for p in ALIASES])
    RT.call(TS['hy_rtt_begin'])
    check('RTT gate %s: targets and aliases unchanged' % gate,
          RT.mem(TS['g_rtt_on'], 1) == b'\0' and before ==
          (RT.r32(0x2E35A4), RT.r32(0x2E35A8), [RT.r32(p + 4) for p in ALIASES]))
    if gate == 'zoom':
        copies.clear(); RT.call(TS['hy_upscale'])
        check('zoomed frame: two-pass fallback retained', copies == [(TMP, BB), (BB, TMP)], copies)

if 'OCC_gocc_frame_pass' in S:
    print('== gov9e GPU occluder pass (stage 1): real D3D SetRenderTarget / Clear / state save + restore')
    ENT = 0x80110000; GV = 0x80200000
    E.stubs[0x181080] = ('VisEntry', 1, lambda a: E.w32(ENT + 12, 0xFFFFFFFF) or ENT)
    E.stubs[0x188180] = ('KickOff', 0, None)
    E.stubs[0x188660] = ('StartPush', 1, lambda a: E.r32(DEV))       # (advancing: every writer stores dev+0)
    E.stubs[0x188680] = ('MakeSpace', 2, lambda a: E.r32(DEV))
    E.stubs[0x189780] = ('x189780', 2, lambda a: E.r32(DEV))       # (push-space helper: keep dev+0 valid)
    E.stubs[0x182AD0] = ('x182ad0', 0, lambda a: E.mu.reg_read(UC_X86_REG_EDX))   # (EDX push in -> push out)
    E.w32(DEV, PB); E.w32(0x2E35A4, BB); E.w32(0x2E35A8, Z); E.call(0x1812C0, args=(BB, Z))
    w0 = [E.r32(x) for x in (BB, Z)]; destroyed.clear()
    E.w32(S['OCC_gocc_stage'], 1); E.w32(S['OCC_gocc_va'], GV); E.w32(S['OCC_gocc_copy'], 0x80240000)
    from unicorn import UC_HOOK_MEM_WRITE
    _wl = []
    _h = E.mu.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, addr, size, val, ud: _wl.append((uc.reg_read(UC_X86_REG_EIP), val)), begin=DEV, end=DEV + 3)
    try:
        E.call(S['OCC_gocc_frame_pass']); err = None
    except Exception as e: err = e
    E.mu.hook_del(_h); print('   dev+0 writes', [(hex(e), hex(v)) for e, v in _wl][:30])
    check('gocc_frame_pass ran (real D3D calls)', err is None, err)
    # (restore's 0x182EB0 path hits a stubbed helper -> dev+0 garbage in the emulator: scan the buffer itself)
    pend = E.r32(DEV); pb = E.mem(PB, 0x800); words = struct.unpack('<%dI' % (len(pb) // 4), pb)
    gi = [i for i, w in enumerate(words) if w == 0x000417D0]
    print('   our RT setup words', [hex(w) for w in words[24:64]])
    print('   push words', len(words), 'pend', hex(pend), 'report at', gi, 'gocc RT data seen', [i for i, w in enumerate(words) if w in (0x80000, 0x92000, 0x200000, 0x212000)][:6])
    check('push: GET_REPORT into the fence slot, after WAIT_FOR_IDLE', gi and words[gi[-1] + 1] == ((ENT & 0x2FFFFFF) | 0x1000000) and words[gi[-1] - 2] == 0x40110, [hex(w) for w in words[:24]])
    check('state restored: render target = back buffer + depth, nothing destroyed, refs balanced',
          E.r32(DEV + 0x40C) == BB and E.r32(DEV + 0x410) == Z and not destroyed and [E.r32(x) for x in (BB, Z)] == w0, (hex(E.r32(DEV + 0x40C)), hex(E.r32(DEV + 0x410))))
    E.w32(ENT + 12, 0)                                               # GPU passed the fence
    E.mu.mem_write(GV + 0x12000, struct.pack('<H', 0x3FFF) * (256 * 144))
    E.call(S['OCC_gocc_frame_read'])
    check('gocc_frame_read: fence seen, buffer read (first / last texel, sum), counted', E.r32(S['OCC_gocc_n']) == 1 and E.r32(S['OCC_gocc_v0']) == 0x3FFF and E.r32(S['OCC_gocc_sum']) == 0x3FFF * 256 * 144 and E.r32(S['OCC_gocc_bad']) == 0)
    print('== gov9e stage 2: depth downsample (A8R8G8B8 view of the depth) + fence; read next frame without waiting')
    E.w32(S['OCC_gocc_stage'], 2); E.w32(DEV, PB); E.mu.mem_write(PB, bytes(0x2000))
    E.stubs[0x181080] = ('VisEntry', 1, lambda a: E.w32(ENT + 12, 0xFFFFFFFF) or ENT)
    w0 = [E.r32(x) for x in (BB, Z)]; destroyed.clear()
    _wl2 = []
    _h2 = E.mu.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, addr, size, val, ud: _wl2.append((uc.reg_read(UC_X86_REG_EIP), val)), begin=DEV, end=DEV + 3)
    try:
        E.call(S['OCC_gocc_post'], args=(832, 468)); err = None
    except Exception as e: err = e
    E.mu.hook_del(_h2); print('   writes', [(hex(e), hex(v)) for e, v in _wl2 if v < 0x80000000][:5], len(_wl2))
    pb = E.mem(PB, 0x800); words = struct.unpack('<%dI' % (len(pb) // 4), pb)
    gi = [i for i, w in enumerate(words) if w == 0x000417D0]
    print('   gi', gi, 'rt', hex(E.r32(DEV + 0x40C)), 'destroyed', destroyed, 'dev+0', hex(E.r32(DEV)), 'entry2', hex(E.r32(S['OCC_gocc2_posted'])))
    check('gocc_post ran, fence pushed, targets restored, nothing destroyed', err is None and gi and E.r32(DEV + 0x40C) == BB and not destroyed and [E.r32(x) for x in (BB, Z)] == w0, err)
    fl = [struct.unpack('<f', struct.pack('<I', w))[0] for w in words]
    uv = [(round(fl[i], 2), round(fl[i + 1], 2)) for i in range(len(words) - 1) if 0 < fl[i] <= 1000 and abs(fl[i] - 832) < 0.01]
    print('   quad texcoords at the source width seen:', uv[:3]); _i = [i for i, w in enumerate(words) if w in (0x43800000, 0x43100000, 0x44500000, 0x43EA0000)]; print('   256/144/832/468 floats at', _i[:12])
    _fz = [(k, round(fl[k], 3)) for k in range(len(words)) if 1.0 <= abs(fl[k]) <= 2000 and words[k] & 0xFFF != 0]
    print('   plausible floats', _fz[:40]); print('   quad region', [(k, hex(words[k]), round(fl[k], 3)) for k in range(236, 266)])
    E.call(S['OCC_gocc_frame_read2'])
    check('frame_read2: fence pending -> nothing read', E.r32(S['OCC_gocc2_ready']) == 0)
    E.w32(S['OCC_gocc_cva'], 0)
    E.mu.mem_write(GV, (struct.pack('<I', 0xFFFFFF00) * (256 * 72)) + (struct.pack('<I', 0x12345600) * (256 * 72)))
    E.w32(ENT + 12, 0); E.call(S['OCC_gocc_frame_read2'])
    check('frame_read2: fence passed -> copied; sky texels / min depth', E.r32(S['OCC_gocc2_ready']) == 1 and E.r32(S['OCC_gocc2_sky']) == 256 * 72 and E.r32(S['OCC_gocc2_min']) == 0x123456)
    E.w32(S['OCC_gocc_stage'], 0)
# ---- task 017: every AA type x every resolution mode through Halo's REAL InitializeFrameBuffers (0x1889F0) with the
# fb pool modelled: valid combinations must allocate inside FB_POOL_HUGE (resolve surface included), and aa_ok (the
# menu's rule) must agree with what res_compute keeps.
print('== task 017: AA types x modes, real InitFB + fb pool model')
E2 = Emu(sys.argv[1], sys.argv[2]); S2 = E2.S
for _k, _v in list(S.items()):
    if _k.startswith('OCC_'): S2.setdefault(_k, _v)                     # (the C symbols, same build)
E2.call(S2['apply_static_patches'])
FB_POOL_HUGE = 0x2A80000
E2.w32(0x192390, DEV)
_allocs = []
def _alloc(a): _allocs.append(a[0]); return 0x80100000 + 0x100000 * len(_allocs)
E2.stubs[S2['fb_pool_alloc']] = ('alloc', 5, _alloc)
PB2 = 0x80600000
E2.w32(DEV, PB2); E2.w32(DEV + 4, PB2 + 0x10000)
for _ad, _n, _fn in ((0x188660, 1, lambda a: PB2), (0x189780, 2, lambda a: PB2), (0x182AD0, 0, None), (0x182B30, 0, None), (0x183DB0, 0, None), (0x181C90, 2, None)):
    E2.stubs[_ad] = ('x', _n, _fn)
def initfb(W, H, ms, bb):
    _allocs.clear()
    for i, v in enumerate([W, H, 6, bb, ms, 1, 0, 0, 1, 0x2a, 0x51, 0, 0, 0, 0, 0]): E2.w32(S2['g_pp'] + 4 * i, v)
    E2.mu.reg_write(UC_X86_REG_ECX, DEV); sp = 0x50F000; E2.w32(sp - 4, S2['g_pp']); sp -= 8; E2.w32(sp, EMU_RET); E2.mu.reg_write(UC_X86_REG_ESP, sp)
    E2.mu.emu_start(0x1889F0, EMU_RET, count=300000)
    return E2.mu.reg_read(UC_X86_REG_EAX) & 0xFFFFFFFF, list(_allocs)
NAMES = ['OFF', '2X', '4X', '2XQ', '4XG', '2XSS-V', '2XSS-H', '4XSS', '4XSSG', 'SEAM']   # (task 022 / 041: index 9 = SEAM, no D3D type)
MODES = [(0, '480P'), (1, '480P ANA'), (2, '480P WIDE'), (3, '720P'), (4, '1080I'), (6, 'DYN')]

agree = True; fit = True; worst = 0; table = []
for mode, mn in MODES:
    row = []
    for idx in range(len(NAMES)):
        E2.w32(S2['g_req_msaa'], idx); E2.w32(S2['g_force_plain'], 0); E2.call(S2['res_compute'], eax=mode)
        kept = E2.r32(S2['g_res_msidx']); ok = E2.call(S2['aa_ok'], eax=idx) if False else None
        E2.mu.reg_write(UC_X86_REG_EBX, mode); E2.call(S2['aa_ok'], eax=idx); ok = E2.mu.reg_read(UC_X86_REG_EAX)
        if (kept == idx) != bool(ok): agree = False; print('   MISMATCH mode %s idx %d kept %d aa_ok %d' % (mn, idx, kept, ok))
        if not ok: row.append('-'); continue
        W, H, ms, bb = E2.r32(S2['g_res_physW']), E2.r32(S2['g_res_physH']), E2.r32(S2['g_res_ms']), E2.r32(S2['g_res_bbcount'])
        if H == 1080: H = 1088
        r, al = initfb(W, H, ms, bb)
        tot = sum(al)
        if ms & 0x3000 and ((ms >> 4) & 0xF) * (ms & 0xF) > 1: tot += (al[2] // max(bb, 1) + 0x3FFF) & ~0x3FFF       # + the 1x resolve surface (resolve_alloc): InitFB allocs = AA back buffer, depth, then bbcount fronts
        worst = max(worst, tot) if mode in (0, 1, 3) else worst
        if r != 0 or tot > FB_POOL_HUGE: fit = False; print('   NO FIT mode %s idx %d: hr %x total %.2f MiB' % (mn, idx, r, tot / 1048576))
        row.append('%.1f' % (tot / 1048576))
    table.append((mn, row))
print('   pool MiB (FB_POOL_HUGE %.1f), columns %s' % (FB_POOL_HUGE / 1048576, NAMES))
for mn, row in table: print('   %-10s %s' % (mn, row))
check('aa_ok (menu) == what res_compute keeps, for every AA index x mode', agree)
check('every offered AA type x mode allocates in Halo\'s InitFB and fits FB_POOL_HUGE (frame buffers + depth + resolve)', fit)
check('ms_types has the 3 new supersample types appended after the old 6, then SEAM (task 041: type 0), ini value order unchanged',
      [E2.r32(S2['ms_types'] + 4 * i) for i in range(10)] == [0, 0x1021, 0x1022, 0x1121, 0x1222, 0x2012, 0x2021, 0x2022, 0x2222, 0] and E2.r32(S2['ms_types'] - 0) == 0 and
      E2.mem(S2['ms_ss'], 10) == bytes([0, 0, 0, 0, 0, 1, 1, 1, 1, 0]) and E2.mem(S2['ms_samples'], 10) == bytes([1, 2, 4, 2, 4, 2, 2, 4, 4, 1]))
# ---- task 017: res_switch itself (the mod's reset path) into every offered AA type, Halo's real InitFB underneath
print('== task 017: res_switch into each AA type (real InitFB; kernel/video/clear calls stubbed)')
for _k in range(16): E2.w32(S2['g_boot_pp'] + 4 * _k, [1280, 720, 6, 0, 0, 1, 0, 0, 1, 0x2a, 0x51, 0, 0, 0, 0, 0][_k])
E2.w32(DEV + 0x2304, 0x80100000); E2.w32(0x80100044, 0x1234); E2.w32(DEV, 0x1234)        # GPU idle: [dev] == [[dev+0x2304]+0x44]
E2.w32(DEV + 0x2198, 1)
_BB, _DS = 0x80200000, 0x80200100; E2.w32(0x2E35A4, _BB); E2.w32(0x2E35A8, _DS)
for _i, _p in enumerate([0x80200200, 0x80200300, 0x80200400, 0x80200500]): E2.w32([0x2E359C, 0x2E35A0, 0x2E35F0, 0x2E35F4][_i], _p)
E2.w32(0x2E35AC, 0x80200600); E2.w32(0x2E35B4, 0x80200700)
def _ctex(a): E2.w32(a[6], 0x80300000); return 0
def _gsurf(a): E2.w32(a[2], 0x80300100); return 0
for _ad, _nm, _n, _fn in [(0x188180, 'KickOff', 0, None), (0x1888F0, 'FreeFB', 0, None), (0x1811E0, 'SurfHelp', 1, lambda a: 0x77),
                          (0x18A018, 'SetVideoMode', 7, None), (0x1812C0, 'SetRT', 2, None), (0x1830A0, 'Clear', 6, None), (0x1849D0, 'Release', 1, None),
                          (0x180E60, 'CreateTex', 7, _ctex), (0x184B60, 'GetSurfLevel', 3, _gsurf), (0x187F50, 'WaitStep', 0, None),
                          (0x18A1A0, 'IsFlipPending', 0, None), (0x181170, 'BlockVBlank', 0, None)]:
    E2.stubs[_ad] = (_nm, _n, _fn)
E2.stubs[0x1889F0] = ('InitFB_real', 1, None); del E2.stubs[0x1889F0]                     # (the real one runs)
_calls = []; _fbs = [0]
_orig_alloc = E2.stubs[S2['fb_pool_alloc']][2]
def _alloc2(a): _calls.append(a[0]); return 0x80100000 + 0x100000 * len(_calls)
E2.stubs[S2['fb_pool_alloc']] = ('alloc', 5, _alloc2)
E2.stubs[S2['resolve_alloc']] = ('resolve_alloc', 0, None)      # (sizes are modelled above; its D3D-surface plumbing needs a real device)
E2.stubs[S2['hybrid_alloc']] = ('hybrid_alloc', 0, None); E2.stubs[S2['aa1x_alloc']] = ('aa1x_alloc', 0, None)
E2.stubs[S2['clear_front_buffers']] = ('clear_front', 0, None); E2.stubs[S2['res_halo_apply']] = ('halo_apply', 0, None)
bad = []; nsw = E2.r32(S2['g_res_switches']); nrun = 0
for mode, mn in MODES:
    for idx in range(len(NAMES)):
        E2.w32(DEV, 0x1234); E2.w32(S2['g_force_reset'], 0); E2.w32(S2['g_req_msaa'], idx); E2.w32(S2['g_force_plain'], 0)
        E2.w32(S2['g_res_cur'], 99); E2.w32(S2['g_cur_ms'], 0xFFFF); _calls.clear(); fb0 = E2.r32(S2['g_res_fallbacks'])         # 99: forces the full reset path
        E2.mu.reg_write(UC_X86_REG_EBX, mode); E2.call(S2['aa_ok'], eax=idx); ok = E2.mu.reg_read(UC_X86_REG_EAX)
        E2.call(S2['res_switch'], eax=mode)
        want = E2.r32(S2['ms_types'] + 4 * idx) if ok else None
        nrun += 1
        if ok and mode != 4 and (E2.r32(S2['g_cur_ms']) != want or E2.r32(S2['g_res_fallbacks']) != fb0 or E2.r32(S2['g_res_cur']) != mode or E2.r32(S2['g_res_last_hr']) != 0):
            bad.append((mn, NAMES[idx], hex(E2.r32(S2['g_cur_ms'])), E2.r32(S2['g_res_fallbacks']) - fb0, hex(E2.r32(S2['g_res_last_hr']))))
        if not ok and E2.r32(S2['g_res_fallbacks']) != fb0: bad.append((mn, NAMES[idx], 'fallback on a clamped request'))
print('   %d switches run, g_res_switches +%d' % (nrun, E2.r32(S2['g_res_switches']) - nsw))
check('res_switch: every offered AA type x mode reaches InitFB as its D3DMULTISAMPLE type, no 720P fallback', not bad and E2.r32(S2['g_res_switches']) - nsw == nrun, bad[:4])
# task 041 (owner D3): SEAM at 1080I: offered, kept, g_seam_on set, and the reset path sees exactly OFF's request
# (no D3D type, the same 1920 x 1088 frame buffers: allocation sizes / count identical to OFF, no fallback)
sw = {}
for idx in (0, 9):
    E2.w32(DEV, 0x1234); E2.w32(S2['g_force_reset'], 0); E2.w32(S2['g_req_msaa'], idx); E2.w32(S2['g_force_plain'], 0)
    E2.w32(S2['g_res_cur'], 99); E2.w32(S2['g_cur_ms'], 0xFFFF); _calls.clear(); fb0 = E2.r32(S2['g_res_fallbacks'])
    E2.call(S2['res_switch'], eax=4)
    sw[idx] = (E2.r32(S2['g_cur_ms']), list(_calls), E2.r32(S2['g_res_fallbacks']) - fb0, E2.r32(S2['g_res_msidx']), E2.mem(S2['OCC_g_seam_on'], 1)[0],
               E2.r32(S2['g_cur_physW']), E2.r32(S2['g_cur_physH']))
print('   1080I res_switch OFF %s / SEAM %s' % (sw[0][:1] + sw[0][2:], sw[9][:1] + sw[9][2:]))
row1080 = dict(table)['1080I']
check('1080I + SEAM: kept (msidx 9, g_seam_on 1), same D3D type / frame-buffer allocations as OFF (1920x1080 phys, InitFB %s MiB = OFF), no fallback'
      % row1080[9], sw[9][0] == sw[0][0] and sw[9][1] == sw[0][1] and sw[9][2] == 0 and sw[9][3:5] == (9, 1) and sw[0][3:5] == (0, 0)
      and sw[9][5:] == (1920, 1080) and row1080[9] == row1080[0] != '-', (sw, row1080))
E2.w32(S2['g_req_msaa'], 0); E2.mu.mem_write(S2['OCC_g_seam_on'], b'\0')
print('ALL OK' if not fails else 'FAILURES')
sys.exit(bool(fails))
