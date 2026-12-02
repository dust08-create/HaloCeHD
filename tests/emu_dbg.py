#!/usr/bin/env python3
"""v2.7 checks: anamorphic, loading override, screenshot, ini, stats overlay. usage: emu_dbg.py build.xbe build.map"""
import sys, struct, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))
src = open(os.path.join(os.path.dirname(__file__), 'emu_res.py')).read().split("E = Emu(sys.argv[1]")[0]
exec(src)
E = Emu(sys.argv[1], sys.argv[2]); S = E.S
E.call(S['apply_static_patches']); E.call(S['res_boot_init'])
D0 = open('base/defaultHaloCE.xbe', 'rb').read()
def stockb(a, n):
    for sva, sra, srs in [(0x11000, 0x1000, 0x16fe40), (0x1d6620, 0x1d0000, 0x1ac28), (0x1f1260, 0x1eb000, 0x6e41c)]:
        if sva <= a < sva + srs: return D0[sra + a - sva: sra + a - sva + n]
print('== anamorphic')
E.call(S['res_compute'], eax=1); E.call(S['res_apply_sites'], eax=0)
print('  UIw', E.r32(S['g_res_UIw']), 'xoff', E.r32(S['g_res_xoff']), 'ana', E.r32(S['g_ana']), 'hd', E.mem(S['g_hd'], 1)[0],
      'scale_x %.3f scale_y %.3f' % (struct.unpack('<f', E.mem(S['scale_x'], 4))[0], struct.unpack('<f', E.mem(S['scale_factor'], 4))[0]))
for nm in ['viewport_scaled', 'viewport_sniper', 'viewport_full']: print('  ', nm, struct.unpack('<4i', E.mem(S[nm], 16)))
jmp = {0x10E32B: 'a0a01f', 0x10E337: 'a0a01f', 0x1EE700: 'aaaa2a', 0x5C651: '00e71e', 0x11A463: '540d'}
print('  nemesis sites applied:', all(E.mem(a, len(v)//2).hex() == v for a, v in jmp.items()))
print('  code2CE', E.mem(0x2CE44, 19).hex())
E.call(S['res_compute'], eax=3); E.call(S['res_apply_sites'], eax=0)
print('  720P: nemesis sites stock:', all(E.mem(a, len(v)//2) == stockb(a, len(v)//2) for a, v in jmp.items()),
      ' sniper', struct.unpack('<4i', E.mem(S['viewport_sniper'], 16)), 'scale_x %.3f' % struct.unpack('<f', E.mem(S['scale_x'], 4))[0])
E.call(S['res_compute'], eax=2)
print('  480W: UIw', E.r32(S['g_res_UIw']), 'xoff', E.r32(S['g_res_xoff']), 'sniper', struct.unpack('<4i', E.mem(S['viewport_sniper'], 16)))
print('== loading override')
E.w32(S['g_res_cur'], 2); E.w32(S['g_res_pending'], -1); E.mu.mem_write(0x2DEA24, b'\x00\x00')
E.stubs[0x189F80] = ('GetCaps', 0, lambda a: 0xE0004)
E.call(S['loading_override_tick'])
print('  tick in 480W -> pending', E.r32(S['g_res_pending']) if E.r32(S['g_res_pending']) < 100 else -1, 'override', E.r32(S['g_loading_override']))
E.w32(S['g_res_pending'], -1); E.call(S['res_request_for_map'])
print('  map-load request during loading -> pending', E.r32(S['g_res_pending']) if E.r32(S['g_res_pending']) < 100 else -1, 'deferred', E.r32(S['g_loading_req']))
E.call(S['loading_override_present'])   # loading frame was seen this frame
print('  present (frame had loading) -> override', E.r32(S['g_loading_override']))
E.mu.mem_write(S['set_res_sp'], bytes([2])); E.call(S['loading_override_present'])
print('  present (no loading frame) -> override', E.r32(S['g_loading_override']), 'pending', E.r32(S['g_res_pending']))
E.w32(S['g_res_cur'], 3); E.w32(S['g_res_pending'], -1); E.call(S['loading_override_tick'])
print('  tick in 720P -> override', E.r32(S['g_loading_override']), 'pending', hex(E.r32(S['g_res_pending'])))
print('== screenshot + ini')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fatx_sim import Fatx      # task 033a: a simulated FATX volume behind both the asm side's kernel pointers and the C side's export table
fs = Fatx(E); fs.hook_asm(S)
class _Files:                  # the old dict view: original path -> bytes
    def _d(s): return {v[0]: v[1] for v in fs.files.values()}
    def get(s, k, d=None): return s._d().get(k, d)
    def __getitem__(s, k): return fs.files[k.lower()][1]
    def __setitem__(s, k, v): fs.files[k.lower()] = [k, bytes(v)]
    def __contains__(s, k): return k.lower() in fs.files
    def items(s): return s._d().items()
    def __iter__(s): return iter(s._d())
files = _Files()
E.mu.mem_map(0xF0600000, 0x400000)   # tiled aperture view (screenshot reads Data|0xF0000000)
FB = 0xF0600000; E.w32(S['g_res_physW'], 1280); E.w32(S['g_res_physH'], 720)
for y in range(720): E.mu.mem_write(FB + y * 5120, struct.pack('<I', 0xFF000000 | y)); E.mu.mem_write(FB + y * 5120 + 5116, struct.pack('<I', 0xEE000000 | y))
SURF = 0x80200800; E.w32(SURF, 0x00040001); E.w32(SURF + 4, 0x00600000); E.w32(SURF + 0xC, 0x11229); E.w32(SURF + 0x10, 0x4F2CF4FF)
E.stubs[0x181520] = ('GetBackBuffer', 3, lambda a: E.w32(a[2], SURF) or 0)
E.stubs[0x1859B0] = ('LockRect(should not be called)', 4, None)
_pool = [0x80A00000]
def _exalloc(a): p = _pool[0]; _pool[0] += (a[0] + 0xFFFF) & ~0xFFFF; return p
E.w32(0x1D66A0, EMU_STUB + 0xF500); E.stubs[EMU_STUB + 0xF500] = ('ExAllocatePool', 1, _exalloc)
for addr, nm, n in [(0x188180, 'KickOff', 0), (0x187F50, 'WaitStep', 0), (0x1849D0, 'Release', 1)]: E.stubs[addr] = (nm, n, None)
E.w32(0x18F800 + 0x2304, 0x80100000); E.w32(0x80100044, 0x55); E.w32(0x18F800, 0x55)
TMP = 0x80C00000
E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xF700); E.w32(0x1D6728, EMU_STUB + 0xF700); E.stubs[EMU_STUB + 0xF700] = ('MmAllocContig', 5, lambda a: TMP)
E.w32(0x1D66DC, EMU_STUB + 0xF710); E.stubs[EMU_STUB + 0xF710] = ('MmFreeContig', 1, None)
def fake_quad(a):          # GPU copy: front (tiled) -> temp (linear); emulate by copying the pattern
    E.mu.mem_write(TMP, bytes(E.mu.mem_read(FB, 5120 * 720))); return 0x55   # = idle fence in this harness
for addr, nm, n, fn in [(0x184E50, 'save', 1, None), (0x184D80, 'setup', 4, None), (0x188660, 'startpush', 1, lambda a: 0x80500000),
                        (0x185100, 'quad', 4, fake_quad), (0x184FE0, 'restore', 1, None)]: E.stubs[addr] = (nm, n, fn)
E.mu.mem_write(FB, b'\x00' * 16)   # direct (tiled) view differs from the GPU copy
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x01')   # pad 3: BACK pressed this frame...
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x14, b'\x05')   # ...while BLACK held (default combo BACK+BLACK)
E.log.clear(); E.call(S['dbg_present_tick'])
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x02'); E.call(S['dbg_present_tick'])   # still held -> no 2nd shot
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x14, b'\x00'); E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x01'); E.call(S['dbg_present_tick'])  # BACK alone -> none
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x14, b'\x01'); E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x09'); E.call(S['dbg_present_tick'])  # BLACK fresh, BACK held -> shot
print('  shots taken (expect 2):', E.r32(S['g_shot_count']))
print('  calls:', sorted(set(l[0] for l in E.log)))
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x10, b'\x00' * 16)
for k, v in sorted(files.items()):
    if k.endswith('.bmp'):
        w, h = struct.unpack('<ii', v[18:26]); r0 = struct.unpack('<I', v[54:58])[0]; px = struct.unpack('<I', v[54 + 719 * 5120: 54 + 719 * 5120 + 4])[0]
        last = struct.unpack('<I', v[-4:])[0]
        print('  %s %d bytes %dx%d bpp %d, row0 %08x row719 %08x last %08x' % (k, len(v), w, h, struct.unpack('<H', v[28:30])[0], r0, px, last))
    else: print('  %s: %s' % (k, v.decode(errors='replace').strip()))
# bad surface (garbage Data) -> txt only, no bmp, no crash
E.w32(SURF + 4, 0x7FF00000); E.w32(S['ptr_MmAllocateContiguous'], EMU_STUB + 0xF720); E.w32(0x1D6728, EMU_STUB + 0xF720); E.stubs[EMU_STUB + 0xF720] = ('MmAllocFail', 5, lambda a: 0)
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x14, b'\x01'); E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x02'); n0 = len(list(files)); E.call(S['dbg_present_tick'])
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x10, b'\x00' * 16)
print('  bad surface -> new files (expect none):', [k for k in files][n0:])
E.mu.mem_write(S['set_res_menu'], bytes([4])); E.mu.mem_write(S['set_stats'], bytes([1])); E.w32(S['g_ini_dirty'], 1)
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x00'); E.call(S['dbg_present_tick'])
ini = files['\\??\\D:\\halo_hd.ini']; print('  ini:\n    ' + ini.decode().replace('\r\n', '\n    '))
files['\\??\\D:\\halo_hd.ini'] = ini.replace(b'res_sp=2', b'res_sp=1').replace(b'wide_filter=0', b'wide_filter=9')
files['\\??\\D:\\halo_hd.ini'] = files['\\??\\D:\\halo_hd.ini'].replace(b'dyn_test=0', b'dyn_test=1')
E.mu.mem_write(S['set_res_menu'], bytes([0])); E.call(S['ini_load'])
print('  ini dyn_test=1 ->', E.r32(S['g_dyn_test'])); E.w32(S['g_dyn_test'], 0)
print('  ini_load -> res_menu', E.mem(S['set_res_menu'], 1)[0], 'res_sp', E.mem(S['set_res_sp'], 1)[0], 'filter (9 rejected)', E.mem(S['set_filter'], 1)[0], 'loaded', E.r32(S['g_ini_loaded']))
print('== fps (GetTickCount)')
TICK = 0x80B00000; E.w32(0x1D6680, TICK); E.w32(S['st_t0'], 0); E.w32(S['st_frames'], 0); E.mu.mem_write(S['set_stats'], b'\x02')
E.mu.mem_write(0x276A5C + 0x28 * 2 + 0x1D, b'\x00')
E.stubs[E.r32(S['ptr_MmQueryStatistics']) or EMU_STUB + 0xF600] = ('MmQ', 1, None); E.w32(S['ptr_MmQueryStatistics'], EMU_STUB + 0xF600); E.stubs[EMU_STUB + 0xF600] = ('MmQ', 1, None)
t = 5000
for f in range(62):
    E.w32(TICK, t); E.call(S['dbg_present_tick']); t += 33 if f % 2 else 34   # ~29.85 fps
print('  fps10 after ~2s @ 33.5ms/frame:', E.r32(S['st_fps10']))
print('== stats overlay')
E.w32(S['st_mmstats'] + 4, 32768); E.w32(S['st_mmstats'] + 8, 11264); E.w32(S['st_fps10'], 299)
E.w32(S['g_fbpool_base'], 0x81000000); E.w32(S['g_fbpool_bump'], 0x8289C000); E.w32(S['g_fbpool_end'], 0x83380000)
E.call(S['res_compute'], eax=3); E.call(S['stats_build'])
t = E.mem(S['st_text'], 256).decode('utf-16le').split('\0')[0]; print('  text:', repr(t))
calls = []
E.stubs[0x035210] = ('tag_loaded', 1, lambda a: calls.append(('tag_loaded', E.mem(a[0], 12), hex(E.mu.reg_read(UC_X86_REG_EDI)))) or 0xE25700E3)
E.stubs[0x04F450] = ('set_draw_mode', 3, lambda a: calls.append(('mode', hex(E.mu.reg_read(UC_X86_REG_ECX)), a, struct.unpack('<4f', E.mem(E.mu.reg_read(UC_X86_REG_EAX), 16)))) or 0)
E.stubs[0x05EAA0] = ('text', 3, lambda a: calls.append(('text', struct.unpack('<4h', E.mem(E.mu.reg_read(UC_X86_REG_EAX), 8)), E.mem(a[2], 200).decode('utf-16le').split(chr(0))[0])) or 0)
E.w32(S['G_TAG_ARRAY'] if 'G_TAG_ARRAY' in S else 0x39CE24, 0x81800000)
E.call(S['dbg_draw_overlay']); E.call(S['dbg_draw_overlay'])
for c in calls: print('  ', c)

print('== anamorphic HUD hook')
E.stubs[0x0E3330] = ('hud_draw', 0, None); vps = []
E.stubs[0x1817F0] = ('SetViewport', 1, lambda a: vps.append(struct.unpack('<4i', E.mem(a[0], 16))) or 0)
PI = 0x80C00000; E.w32(0x2FAD20, PI)
for mode, players in [(1, 1), (1, 2), (3, 1)]:
    E.call(S['res_compute'], eax=mode); E.mu.mem_write(PI + 0x24, struct.pack('<H', players)); vps.clear(); E.log.clear()
    E.call(S['hud_draw_hook'])
    print('  mode %d players %d: hud_draw called %s, viewports %s, restore->full %s' % (mode, players, any(l[0] == 'hud_draw' for l in E.log), vps, E.r32(S['hud_vp_restore']) == S['viewport_full']))

print('== screenshot keys capture')
E.mu.mem_write(S['set_shot'], b'\x03'); E.mu.mem_write(S['g_shot_prev'], b'\x00'); E.call(S['shot_opt_saved'])
print('  CUSTOM selected -> cap_state', E.r32(S['g_cap_state']))
E.stubs[0x0E3750] = ('input_update', 0, None)
P = 0x276A5C
def frame(held):   # held: dict offset->ticks for pad 0
    E.mu.mem_write(P, b'\x00' * 0xA0)
    for o, t in held.items(): E.mu.mem_write(P + o, bytes([t]))
    E.call(S['input_update_hook'])
    return E.mem(P, 0xA0) == b'\x00' * 0xA0
cleared = [frame({0x10: 9})]                       # A still held from ACCEPT
cleared += [frame({})]                             # released -> recording
for i in range(10): cleared.append(frame({0x15: i + 1, 0x1E: i + 1}))   # WHITE + L3 held 10 frames
cleared.append(frame({}))                          # release -> recorded
print('  state', E.r32(S['g_cap_state']), 'mask %04x (WHITE|L3 = 4020)' % E.r32(S['g_shot_custom']), 'game input blocked every frame:', all(cleared))
print('  text:', E.mem(S['g_cap_text_done'], 120).decode('utf-16le').split(chr(0))[0])
for i in range(95): frame({})
print('  after result shown -> state', E.r32(S['g_cap_state']), 'input passes:', not frame({0x10: 1}))
E.call(S['shot_combo_mask']); print('  combo mask now %04x' % E.mu.reg_read(UC_X86_REG_EAX))
E.w32(S['g_ini_dirty'], 1); E.call(S['dbg_present_tick'])
ini = files['\\??\\D:\\halo_hd.ini'].decode(); print('  ini tail:', ini.strip().splitlines()[-3:])
E.w32(S['g_shot_custom'], 0); E.call(S['ini_load']); print('  ini_load custom %04x prev %d' % (E.r32(S['g_shot_custom']) & 0xffff, E.mem(S['g_shot_prev'], 1)[0]))
print('== visibility divisor / 1080 tiling')
E.stubs[0x063460] = ('get_vis', 0, lambda a: 4000)
for d in (1, 2, 4):
    E.w32(S['g_vis_div'], d); E.call(S['vis_result_hook']); print('  div %d -> %d' % (d, E.mu.reg_read(UC_X86_REG_EAX)))
E.call(S['tile1080_apply']); print('  tiling (always)', E.mem(0x188BA8, 2).hex(), E.mem(0x188C6A, 2).hex())

print('== crash log')
E.w32(S['g_crash_buf'], 0x80D00000)
E.w32(S['ptr_MmIsAddressValid'], EMU_STUB + 0xF730); E.stubs[EMU_STUB + 0xF730] = ('MmIsAddressValid', 1, lambda a: 1 if 0x80000000 <= a[0] < 0x81000000 or 0x10000 <= a[0] < 0x445000 else 0)
for i, (c, v1, v2) in enumerate([(1, 3, 0x1021), (2, 3, 0), (3, 0, 3), (4, 0x80800000, 0x1021)]):
    E.mu.reg_write(UC_X86_REG_ECX, v2); E.mu.reg_write(UC_X86_REG_EDX, v1); E.call(S['bc_add'], eax=c)
REC, CTX, PTRS, STK = 0x80E00000, 0x80E00100, 0x80E00400, 0x80E10000
E.w32(REC, 0xC0000005); E.w32(REC + 0xC, 0x3B6123); E.w32(REC + 0x14, 0); E.w32(REC + 0x18, 0xDEAD0000)
regs = [0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x3B6123, 0x8, 0x10246, STK, 0x10]
for i, r in enumerate(regs): E.w32(CTX + 0x208 + 4 * i, r)
for i in range(96): E.w32(STK + 4 * i, 0xAB000000 + i)
E.w32(PTRS, REC); E.w32(PTRS + 4, CTX)
E.call(S['crash_filter'], args=(PTRS,))
log = files.get('\\??\\D:\\crash.log', b'').decode()          # (a release build writes no crash.log: D-arch-64, #249)
print('  returned', E.mu.reg_read(UC_X86_REG_EAX), 'log bytes', len(log))
for l in log.splitlines():
    if not l.startswith('80E0') or l.startswith('80E10000'): print('   |', l[:110])
E.w32(S['g_debug_log'], 1); E.w32(S['g_in_crash'], 0)
E.mu.reg_write(UC_X86_REG_ECX, 0); E.mu.reg_write(UC_X86_REG_EDX, 1); E.call(S['bc_add'], eax=5)
print('  debug.log lines:', len(files.get('\\??\\D:\\debug.log', b'').decode().splitlines()))
