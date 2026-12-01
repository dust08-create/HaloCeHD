#!/usr/bin/env python3
"""emu_hybvb.py - #179: the S-HYB rigid conversion (src/seam_hyb.c semh_build) must write exactly the bytes it allocated.
HW 11-30: a console hard lock with S-HYB pinned; probable cause = a VB overflow: the size pass chose the 48 B (F2) / 72 B (F1) edge format from the
node's STORED sphere radius, the emit pass from that radius ENLARGED to every face plane's distance from the centre (R = max(r, |plane d|) * 1.0001 + 1e-6),
so a node with a stored radius < 4 whose planes push R >= 4 (class 5 = F1) was sized 48 and written 72 B per edge (1.5x the chunk).
Fixture: emu_gpu.py's real S-HYB world (Halo's D3D, the SEAM model path), like emu_geaa_stress.py (ONE hook line spliced in at the end of its task-100 section;
if the anchor moves this test FAILS saying so). A lumpy unit-radius mesh is drawn on S-CPU until its CPU table is resident; every face plane's d is then
moved 6 units out in guest memory (the stored sphere stays ~1: class 3 = F2 by the stored radius, class 5 = F1 by the planes); S-HYB is forced and the part converts.
Checks (the real compiled semh_build): the node's stored radius < 4 and its R >= 4 (the fixture does what it claims), the node format follows its R (F1), the VB bytes the
header describes (sum of the node's edges x 72 / 48) equal the recorded bytes and the pool chunk's payload (nothing written past the allocation).
usage: emu_hybvb.py build.xbe build.map"""
import os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
EMU_GPU = os.path.join(HERE, 'emu_gpu.py')
ANCHOR = '            for h_ in h100: mu.hook_del(h_)\n'
HOOK = '            __HYBVB__(globals(), locals())\n'
fails, ran = [], []


def check(name, ok, info=''):
    print('  %-120s %s %s' % (name, 'OK' if ok else 'FAIL', info), flush=True)
    if not ok: fails.append(name)
    return ok


class _Done(Exception): pass


def body(G, L):
    ran.append(1)
    N = dict(G); N.update(L)
    mu, r, w, mem, SMS, NM32, scall, f32 = (N[k] for k in ('mu', 'r', 'w', 'mem', 'SMS', 'NM32', 'scall', 'f32'))
    mesh, CAM0, mats, ctx, sh, fr100, setpath = (N[k] for k in ('mesh', 'CAM0', 'mats', 'ctx', 'sh', 'fr100', 'setpath'))
    print('---- #179: S-HYB conversion: written VB bytes == allocated (node format from the enlarged radius, one decision)', flush=True)
    setpath(0); scall(NM32['sem_reset'])
    m = mesh(64, 8, 6, amp=0.08)
    pos = [CAM0[0][0] + 8.0, CAM0[0][1], CAM0[0][2]]

    def field():
        mu.mem_write(mats, struct.pack('<13f', *[f32(x) for x in [1.0, 1, 0, 0, 0, 1, 0, 0, 0, 1] + pos]))
        mu.mem_write(ctx + 0xAC, struct.pack('<4f', *pos, 1.15)); w(SMS('g_sem_datum'), N['MOD'] + 0x3000)
        scall(SMS('occ_scen_part'), ctx, m['part'], sh)

    def find():
        q = r(SMS('sem_all'))
        while q and r(q + 28) != m['part']: q = r(q + 4)
        return q
    q = 0
    for _ in range(12):
        fr100(field); q = find()
        if q and r(q + 40) == 1 and r(q + 24): break
    if not check('179 fixture: the part has a resident CPU table (state 1)', bool(q) and r(q + 40) == 1 and bool(r(q + 24))): raise _Done()
    tab, ne, nf, nn = r(q + 24), r(q + 20), struct.unpack('<H', mem(q + 80, 2))[0], struct.unpack('<H', mem(q + 82, 2))[0]
    o_f = (4 * (nn + 1) + 3) & ~3; o_e = o_f + 12 * nf; sp = tab + o_e + 8 * ne
    for j in range(nf):                                          # every face plane 6 units further out: |d| ~ 6 >= 4 (node space)
        d = struct.unpack('<f', mem(tab + o_f + 12 * j + 8, 4))[0]
        mu.mem_write(tab + o_f + 12 * j + 8, struct.pack('<f', f32(d - 6.0 if d < 0 else d + 6.0)))
    r0 = [struct.unpack('<f', mem(sp + 16 * k + 12, 4))[0] for k in range(nn)]
    check('179 fixture: a node with edges has a stored radius in (0, 4)', any(0.0 < x < 4.0 for x in r0), str(r0))
    w(SMS('semh_lock'), 0); w(SMS('semh_hold'), 0); setpath(1); w(SMS('semh_want'), 1)   # (forced S-HYB; the window's want)
    for _ in range(60):
        fr100(field); q = find()
        if r(q + 92): break
    hc = lambda k: r(SMS('seam_hyc') + 4 * N['SHN'].index(k))
    if not check('179 the part converted (an edge VB is resident)', bool(r(q + 92)),
                 'want %d mine %d state %d hbytes %d conv %d cfail %d cref %d' % (r(SMS('semh_want')), r(SMS('semh_mine')), r(q + 40), r(q + 100), hc('CONV'), hc('CFAIL'), hc('CREF'))): raise _Done()
    hyb, hvb, hbytes = r(q + 88), r(q + 92), r(q + 100) & 0x7FFFFFFF
    el = {}; tot = 0; ok_fmt = True; info = []
    for k in range(nn):
        b = mem(hyb + 48 * k, 48)
        qq = struct.unpack_from('<4f', b, 16); rc = struct.unpack_from('<4H', b, 38); fmt, cls = b[46], b[47]
        n = sum(rc); tot += n * (72 if fmt else 48)
        if n:
            info.append((k, r0[k], qq[3], cls, fmt))
            if r0[k] < 4.0 <= qq[3] and fmt != 1: ok_fmt = False
    check('179 a node with stored radius < 4 and R >= 4 is stored F1 (72 B)', ok_fmt and any(i[1] < 4.0 <= i[2] and i[4] == 1 for i in info), str(info))
    chunk = r(hvb - 8)
    check('179 the VB the header describes equals the recorded bytes', tot == hbytes, 'header %d recorded %d' % (tot, hbytes))
    check('179 the pool chunk holds exactly it (no write past the allocation)', chunk == ((tot + 7) & ~7) + 8, 'chunk %d need %d' % (chunk, ((tot + 7) & ~7) + 8))
    raise _Done()


def main():
    if len(sys.argv) < 3: sys.exit(__doc__)
    src = open(EMU_GPU).read()
    if src.count(ANCHOR) != 1:
        check('179 the hook anchor is in tests/emu_gpu.py once (%r)' % ANCHOR.strip(), False, 'found %d: update ANCHOR in tests/emu_hybvb.py' % src.count(ANCHOR))
        print('FAILED: %d' % len(fails)); sys.exit(1)
    src = src.replace(ANCHOR, HOOK + ANCHOR)
    os.environ['EMU_GPU_ONLY'] = 'seam'; os.environ['EMU_SEAM_ONLY'] = '100'
    sys.argv = [EMU_GPU] + sys.argv[1:3]; sys.path.insert(0, HERE)
    ns = {'__name__': '__main__', '__file__': EMU_GPU, '__HYBVB__': body}
    try: exec(compile(src, EMU_GPU, 'exec'), ns)
    except _Done: pass
    except SystemExit as e:
        if not ran: check('179 the hook ran (emu_gpu reached the end of its S-HYB section)', False, 'emu_gpu exited %s first (no S-HYB symbols? a FAIL above)' % e.code)
    if not ran and not fails: check('179 the hook ran', False, 'emu_gpu ended without reaching it')
    pre = ns.get('fails') or []
    if pre: print('  (emu_gpu\'s own S-HYB checks before the hook: %d FAIL: %s)' % (len(pre), pre[:3]))
    allf = fails + list(pre)
    print('ALL OK' if not allf else 'FAILED: %d' % len(allf))
    sys.exit(1 if allf else 0)


main()
