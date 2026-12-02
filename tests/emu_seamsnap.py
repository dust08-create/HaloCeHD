#!/usr/bin/env python3
"""#305 (child of #297): SEAM's per-frame window snapshot (se_rows / se_cam / se_nw / se_snapf, seam_frame_begin) is taken by the window
window hook (occ_fhook -> occ_collect -> occ_restore_win -> seam_frame_begin), not by occ_frame, so a BSP-less shot (0x2D2B80 = 0: occ_collect leaves before occ_frame, the a10 opening space shot)
still gets one. Drives the REAL compiled hook (occ_fhook -> occ_collect -> occ_restore_win -> seam_frame_begin [-> occ_frame]) in the emulator, nothing stubbed
but Halo's BSP walk / collection and the allocator (the same Env as tests/emu_occframe.py).
 A. BSP-less window (0x2D2B80 = 0): occ_frame entered 0 times, seam_frame_begin entered once, se_snapf == occ_frame_no + 1, se_rows == the
    window-begin mirror g_vsm_win, se_cam == CAM_POS, se_nw == |row0|^2, |row3|^2, occ_valid 0 (seam_post then drops the BSP source for the frame; tests/emu_gpu.py)
 B. window with a BSP (0x2D2B80 = 1): occ_frame entered once, seam_frame_begin ONCE (not once more from occ_frame), snapshot as in A, occ_valid 1
 C. refused windows take no snapshot: mirror pass (0x2FC6C0 word 1), split window 1, mirrored camera (0x2FC6EC), g_seam_on 0 (one compare, nothing snapshotted)
 D. stale: after occ_publish (occ_frame_no++) the snapshot no longer satisfies seam_post's test (se_snapf != occ_frame_no + 1) until the next window
    takes one; a frame with no window keeps the old one stale. (seam_post's SKNOSNAP refusal itself: tests/emu_gpu.py, the 305 checks.)
 E. the test can fail: --base base.xbe base.map (the pre-#305 build, only occ_frame calls seam_frame_begin): A fails there, B holds
usage: emu_seamsnap.py new.xbe [new.map] [--base base.xbe base.map]   (TELEM / ptagent build: SE_SRC0 = seam_src; needs PYTHONPATH=tests)"""
import sys, struct, os
ARGV = sys.argv[:]
BASE0 = None
if '--base' in ARGV:
    i_ = ARGV.index('--base'); BASE0 = ARGV[i_ + 1:i_ + 3]; del sys.argv[i_:i_ + 3]
if len(sys.argv) == 2: sys.argv.append(os.path.splitext(sys.argv[1])[0] + '.map')
_src = open(os.path.join(os.path.dirname(__file__), 'emu_occframe.py')).read().split("def rand_cam(rg):")[0]
_src = _src.replace("A = Env(", "A_ = Env(")
exec(_src)
BASE = BASE0

class SeamEnv(Env):
    def __init__(s, xbe, mapf):
        Env.__init__(s, xbe, mapf)
        S = s.S; mu = s.mu
        s.hook_n = {'frame': 0, 'begin': 0}
        mu.hook_add(UC_HOOK_CODE, lambda uc, a, z, ud: s.hook_n.__setitem__('begin', s.hook_n['begin'] + 1), begin=S['OCC_seam_frame_begin'], end=S['OCC_seam_frame_begin'])
        mu.hook_add(UC_HOOK_CODE, lambda uc, a, z, ud: s.hook_n.__setitem__('frame', s.hook_n['frame'] + 1), begin=S['OCC_occ_frame'], end=S['OCC_occ_frame'])
        if 'OCC_seam_src' not in S: print('SKIP: not a TELEM build (SE_SRC0 = 15 constant: se_model_begin needs the whole model environment, see tests/emu_gpu.py)'); sys.exit(0)
        s.E.w32(S['OCC_seam_src'], 1)                                 # the BSP source only: se_model_begin returns at once (the snapshot is what is under test)
        s.seam(1)
    def seam(s, on):
        s.mu.mem_write(s.S['OCC_g_seam_on'], bytes([on])); s.mu.mem_write(s.S['OCC_g_seam_menu'], bytes([on]))
    def rows(s, tag):
        """a window-begin mirror: 32 distinct, well-formed floats (row 0 and 3 non-zero)"""
        v = [f32(0.5 + 0.25 * i + tag) for i in range(32)]
        s.mu.mem_write(s.S['OCC_g_vsm_win'], F(*v)); return v
    def frame_window(s, bsp, mirror=0, idx=0, npl=1, mirrored=False, tag=1.0):
        E = s.E; S = s.S
        s.mu.mem_write(0x2D2B80, bytes([1 if bsp else 0]))
        s.cam(1.5, -2.0, 3.0, (1, 0, 0), (0, 0, 1), mirrored); s.window(mirror, idx, npl)
        v = s.rows(tag); E.w32(S['OCC_se_snapf'], 0)
        s.hook_n['frame'] = s.hook_n['begin'] = 0
        E.call(S['occ_fhook'])
        return v
    def snap(s):
        E = s.E; S = s.S
        return dict(f=s.hook_n['frame'], b=s.hook_n['begin'], snapf=E.r32(S['OCC_se_snapf']), fno=E.r32(S['OCC_occ_frame_no']), valid=E.r32(S['OCC_occ_valid']),
                    rows=struct.unpack('<32f', E.mem(S['OCC_se_rows'], 128)), cam=struct.unpack('<3f', E.mem(S['OCC_se_cam'], 12)),
                    nw=struct.unpack('<2f', E.mem(S['OCC_se_nw'], 8)))

def sq3(r): return f32(f32(f32(r[0] * r[0]) + f32(r[1] * r[1])) + f32(r[2] * r[2]))
def good(sn, v, cam=(1.5, -2.0, 3.0)):
    return (sn['snapf'] == sn['fno'] + 1 and list(sn['rows']) == v and sn['cam'] == tuple(f32(c) for c in cam)
            and abs(sn['nw'][0] - sq3(v[0:4])) <= 1e-4 * sn['nw'][0] and abs(sn['nw'][1] - sq3(v[12:16])) <= 1e-4 * sn['nw'][1])

A = SeamEnv(sys.argv[1], sys.argv[2])
print('== A: BSP-less window (0x2D2B80 = 0): the culler never reaches occ_frame, SEAM still snapshots')
v = A.frame_window(False); sn = A.snap()
check('occ_frame entered %d times (0: the glue leaves at once), seam_frame_begin entered %d (1), occ_valid %d (0)' % (sn['f'], sn['b'], sn['valid']), sn['f'] == 0 and sn['b'] == 1 and sn['valid'] == 0)
check('se_snapf == occ_frame_no + 1 (%d vs %d), se_rows == g_vsm_win, se_cam == CAM_POS, se_nw == |row0|^2, |row3|^2' % (sn['snapf'], sn['fno'] + 1), good(sn, v), (sn['rows'][:4], v[:4], sn['nw']))
print('== B: window with a BSP (0x2D2B80 = 1): occ_frame runs, the snapshot is taken once')
v = A.frame_window(True, tag=2.0); sn = A.snap()
check('occ_frame entered %d (1), seam_frame_begin entered %d (1: not again from occ_frame), occ_valid %d (1)' % (sn['f'], sn['b'], sn['valid']), sn['f'] == 1 and sn['b'] == 1 and sn['valid'] == 1)
check('snapshot as in A', good(sn, v))
print('== C: windows that take no snapshot (the old rules): mirror pass, split window 1, mirrored camera')
for name, kw in (('mirror pass (0x2FC6C0 word 1)', dict(mirror=1)), ('split window 1', dict(idx=1, npl=2)), ('mirrored camera (0x2FC6EC)', dict(mirrored=True))):
    for bsp in (False, True):
        v = A.frame_window(bsp, tag=3.0, **kw); sn = A.snap()
        check('%s, bsp %d: seam_frame_begin ran %d, but se_snapf stays 0 (no snapshot) and se_rows untouched' % (name, bsp, sn['b']), sn['snapf'] == 0 and list(sn['rows']) != v)
A.seam(0)
v = A.frame_window(False, tag=4.0); sn = A.snap()
check('g_seam_on 0: seam_frame_begin entered %d (returns at its first compare, as it did inside occ_frame), no snapshot' % sn['b'], sn['b'] == 1 and sn['snapf'] == 0 and list(sn['rows']) != v)
A.seam(1)
print('== D: stale snapshots')
v = A.frame_window(False, tag=5.0); sn = A.snap()
ok0 = good(sn, v)
A.E.w32(A.S['OCC_occ_frame_no'], sn['fno'] + 1)                      # occ_publish: the frame ended
sn2 = A.snap()
check('after the frame ends (occ_frame_no++): snapshot taken %s, now stale (se_snapf %d != occ_frame_no + 1 = %d): seam_post refuses' % (ok0, sn2['snapf'], sn2['fno'] + 1),
      ok0 and sn2['snapf'] != sn2['fno'] + 1)
v = A.frame_window(False, tag=6.0); sn3 = A.snap()
check('the next frame\'s window takes a fresh one (se_snapf %d == occ_frame_no + 1 = %d)' % (sn3['snapf'], sn3['fno'] + 1), good(sn3, v))
print('== E: the test can fail: the same checks on the BASE build (pre-#305: only occ_frame takes the snapshot) must fail A and pass B')
if BASE:
    B = SeamEnv(*BASE)
    v = B.frame_window(False); sn = B.snap()
    check('base, BSP-less window: no snapshot (se_snapf %d, occ_frame entered %d): the defect, A fails there' % (sn['snapf'], sn['f']), not good(sn, v) and sn['snapf'] == 0 and sn['f'] == 0)
    v = B.frame_window(True, tag=2.0); sn = B.snap()
    check('base, window with a BSP: snapshot taken once from occ_frame (B holds on base too: no regression there)', good(sn, v) and sn['f'] == 1 and sn['b'] == 1)
else: print('  (no --base: the negative control is skipped)')
print('ALL OK' if not fails else 'FAILURES: ' + ', '.join(fails))
sys.exit(0 if not fails else 1)
