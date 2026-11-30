#!/usr/bin/env python3
"""mem64_job.py - task 107: the STOCK 64 MB MEMORY run on the 128 MB dev console. ATTENDED RUN ONLY: the owner must be at the console
(a mem64 boot that does not fit can stop in Halo's fatal error 8 at the XPhysicalAlloc blocks or lock in D3D: power-cycle + console-up).

  python3 tools/measure/mem64_job.py BUILD --attended [--scenes b30_battle,battle1] [--phases a,a_slow] [--seconds 75]
                                     [--kb 65536] [--fbkb 0] [--probe 600] [--res keep|480p|720p] [--keep] [--tag NAME]
  python3 tools/measure/mem64_job.py --evaluate telemetry/mem64/RUN/result.json      (re-score, no console)

BUILD = a telem (or study) build of task 107 or later (FLIGHTREC: m64_st). Steps (a hw-bridge job: it holds the pm lease):
  0. --res 480p / 720p: the boot resolution (set_res_menu / sp / mp, saved with the arm, restored before the disarm save). The 720P
     default (triple-buffered, ~14 MiB of frame buffers) is not expected to fit next to Halo's 51.3 MiB of fixed blocks: run 480p first
     (the baseline: does stock Halo + our mod boot and play in 64 MB?), then 720p (the gap the v3 64 MB design must close)
  1. arm: poke m64_req 1 + m64_kb / m64_fbkb / m64_probe, g_ini_dirty 1 -> the game writes mem64=1 into D:\\halo_hd.ini
  2. relaunch (launch_net dev.xbe): kernel_init builds the wall; read m64_st: state must be 1 (wall up), short_kb 0
  3. per scene (tools/measure/geaa_accept_job.py's scene load + scripted pan route, the GEAA acceptance phases given): m64_st and the
     pool-refusal flags before / after -> memory pressure: failed allocations by stock code (Halo / XDK: fatal 8, heap growth, D3D
     frame buffers) and by our cave (workload refusals), the free-page minimum, the largest free block, dev / mod KB
  4. finally (also on a failure): m64_req 0, g_ini_dirty 1 (the ini loses the mem64 lines) and, unless --keep, a relaunch into a normal
     128 MB boot. If the console is down: the owner power-cycles; the ini still says mem64=1 until a build saves it (console-up, then
     `poke m64_req 00000000` + `poke g_ini_dirty 01000000`, or delete the mem64 line by hand).
Exit 0 = ran, no stock out-of-memory and the GEAA acceptance of every scene passed; 1 = memory pressure or acceptance FAIL (the report
says which); 2 = setup / usage (not attended, not a mem64 build, the wall did not come up); 3 = console down (attended: power-cycle).
Output: telemetry/mem64/<tag>_<time>/result.json + summary.txt. The decode / verdict part is pure."""
import argparse, json, os, struct, sys, time

MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools')); sys.path.insert(0, os.path.join(MOD, 'tools', 'aa_eval')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# src/dev/mem64.c m64_st[] word order (enum M64_*)
M64_NAMES = ('state', 'total_p', 'budget_p', 'avail_p', 'wall_kb', 'wall_up_kb', 'dev_kb', 'dev_peak_kb', 'mod_kb', 'mod_peak_kb',
             'free_max_kb', 'avail_min_kb', 'fail_contig', 'fail_pool', 'fail_vm', 'fail_mod', 'fail_dev', 'short_kb', 'slack',
             'boot_avail_p', 'dev_img_kb', 'bal_n', 'last_fail_sz', 'last_fail_ra', 'fb_kb', 'fail_stock', 'probe_n', 'free_min_kb',
             'samples', 'busy_skip')
STATES = {0: 'off', 1: 'wall up', 2: 'stock-RAM console (nothing walled)', 3: 'MmQueryStatistics failed'}
FAILS = ('fail_contig', 'fail_pool', 'fail_vm', 'fail_mod', 'fail_dev', 'fail_stock')
# pool refusal / fallback flags the mod already keeps (optional: absent symbols are listed, not fatal)
POOL_FLAGS = (('pbc_alloc_failed', 1), ('ip_alloc_failed', 1), ('g_fbpool_kernel', 4), ('g_fbpool_live', 4), ('fr_mem_overflow', 4))
RES = {'keep': None, '480p': 0, '720p': 3}          # list_res index (20_menu.asm)
RES_SYMS = ('set_res_menu', 'set_res_sp', 'set_res_mp')
LOW_FREE_KB = 1024        # a free-page minimum under 1 MB is reported as pressure (the kernel / XDK need headroom)


# ======================================================================================================== pure part (no console)
def decode(words):
    d = dict(zip(M64_NAMES, words))
    d['slack'] = struct.unpack('<i', struct.pack('<I', d.get('slack', 0) & 0xffffffff))[0]
    d['state_name'] = STATES.get(d.get('state'), '?')
    return d


def pressure(before, after, flags_before=None, flags_after=None):
    """findings (list of (severity, text)) between two decoded m64 blocks; severity 'fail' = the stock budget did not hold"""
    out = []
    for k in FAILS:
        dv = (after.get(k, 0) - before.get(k, 0)) & 0xffffffff
        if not dv: continue
        sev = 'fail' if k in ('fail_stock', 'fail_vm') else 'warn'
        out.append((sev, '%s +%d (last %d B from 0x%x)' % (k, dv, after.get('last_fail_sz', 0), after.get('last_fail_ra', 0))))
    if after.get('avail_min_kb') and after['avail_min_kb'] < LOW_FREE_KB:
        out.append(('warn', 'free pages fell to %d KB (< %d KB)' % (after['avail_min_kb'], LOW_FREE_KB)))
    if after.get('short_kb'):
        out.append(('warn', 'the wall is %d KB short (the game saw more than the budget)' % after['short_kb']))
    for k, v in (flags_after or {}).items():
        b = (flags_before or {}).get(k, 0)
        if k == 'g_fbpool_live': continue
        if v and v != b: out.append(('warn', 'pool flag %s %s -> %s' % (k, b, v)))
    return out


def scene_summary(name, r):
    a = r.get('m64_after') or {}; b = r.get('m64_before') or {}
    L = ['== %s: GEAA acceptance %s' % (name, 'PASS' if r.get('geaa_pass') else 'FAIL' if 'geaa_pass' in r else 'not run'),
         '   free %d KB (min %d KB), largest block %d KB (min %d KB), wall %d KB (upper %d KB, short %d KB, slack %d B)' % (
             a.get('avail_p', 0) * 4, a.get('avail_min_kb', 0), a.get('free_max_kb', 0), a.get('free_min_kb', 0), a.get('wall_kb', 0),
             a.get('wall_up_kb', 0), a.get('short_kb', 0), a.get('slack', 0)),
         '   dev %d KB (peak %d), mod pools %d KB (peak %d), fb pool %d KB' % (a.get('dev_kb', 0), a.get('dev_peak_kb', 0), a.get('mod_kb', 0),
                                                                          a.get('mod_peak_kb', 0), a.get('fb_kb', 0))]
    f = pressure(b, a, r.get('flags_before'), r.get('flags_after'))
    L += ['   %s: %s' % (s.upper(), t) for s, t in f] or ['   no failed allocation, no pool refusal']
    if r.get('error'): L.append('   ERROR: %s' % r['error'])
    return L, f


def verdict(top):
    """top['pass']: the wall was up, every scene ran, no 'fail' finding, every GEAA acceptance passed"""
    ok = (top.get('boot') or {}).get('state') == 1 and bool(top.get('scenes'))
    lines = ['mem64 run %s  build %s  budget %s KB  boot: %s' % ('?', top.get('build'), top.get('kb'), (top.get('boot') or {}).get('state_name'))]
    for name, r in (top.get('scenes') or {}).items():
        L, f = scene_summary(name, r); lines += L
        ok = ok and not r.get('error') and r.get('geaa_pass', False) and not any(s == 'fail' for s, _ in f)
    top['pass'] = ok
    lines[0] = lines[0].replace('?', 'PASS' if ok else 'FAIL', 1)
    return '\n'.join(lines) + '\n'


# ======================================================================================================== the console part
def read_m64(con):
    return decode(con.u32s('m64_st', len(M64_NAMES)))


def read_flags(con, hw):
    out = {}
    for sym, n in POOL_FLAGS:
        if not con.has(sym): continue
        b = con._call(hw._peek, con.addr(sym), n)
        out[sym] = b[0] if n == 1 else struct.unpack('<I', b)[0]
    return out


def ini_save(con, rig, timeout=20):
    rig.poke('g_ini_dirty', '01000000'); t = time.time()
    while time.time() - t < timeout:
        time.sleep(1)
        if not con.u32s('g_ini_dirty', 1)[0]: return True
    return False


def arm(rig, a, on):
    rig.poke32('m64_req', 1 if on else 0)
    if on:
        rig.poke32('m64_kb', a.kb); rig.poke32('m64_fbkb', a.fbkb); rig.poke32('m64_probe', a.probe)
    return ini_save(rig.con, rig)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('build', nargs='?'); ap.add_argument('--attended', action='store_true', help='REQUIRED: the owner is at the console')
    ap.add_argument('--scenes', default='b30_battle,battle1'); ap.add_argument('--phases', default='a,a_slow')
    ap.add_argument('--route', default='pan_only'); ap.add_argument('--seconds', type=float, default=75.0)
    ap.add_argument('--kb', type=int, default=65536, help='the budget (ini m64_kb)'); ap.add_argument('--fbkb', type=int, default=0, help='FB pool KB under mem64 (0 = none)')
    ap.add_argument('--probe', type=int, default=600, help='largest-block probe period in frames (0 = off)')
    ap.add_argument('--res', choices=sorted(RES), default='keep', help='boot resolution for the run (restored at the end)')
    ap.add_argument('--keep', action='store_true', help='no relaunch into a normal boot at the end (the ini is still cleared)')
    ap.add_argument('--tag'); ap.add_argument('--evaluate', metavar='RESULT_JSON')
    a = ap.parse_args(argv)
    if a.evaluate:
        top = json.load(open(a.evaluate)); txt = verdict(top); print(txt, end=''); return 0 if top['pass'] else 1
    if not a.build: ap.error('BUILD (or --evaluate RESULT_JSON)')
    if not a.attended:
        print('mem64_job: ATTENDED RUN ONLY (a mem64 boot can lock the console): pass --attended with the owner present', file=sys.stderr); return 2
    import hw, geaa_accept_job as GA
    rel = 'mod/telemetry/mem64/%s_%s' % (a.tag or a.build, time.strftime('%Y%m%d-%H%M%S'))
    out_dir = os.path.join((os.environ.get('HW_DATA_DIR') or MOD), *rel.split('/')[1:]); os.makedirs(out_dir, exist_ok=True)
    tok = hw.acquire('pm', task='107 mem64', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    os.environ['HW_OWNER'], os.environ['HW_TOKEN'] = 'pm', t; hw.OWNER, hw.TOKEN = 'pm', t
    top = {'build': a.build, 'kb': a.kb, 'fbkb': a.fbkb, 'time': time.strftime('%Y-%m-%d %H:%M:%S'), 'scenes': {}}
    rc = 2; armed = False; res_orig = None
    th = GA.jload(GA.THRESH)
    try:
        print('ensure_build', hw.ensure_build(a.build), flush=True)
        rig = GA.Rig(rel, a.build); con = rig.con
        if not con.has('m64_st') or not con.has('m64_req'):
            print('build %s has no m64_st / m64_req (not a task-107 telem / study build)' % a.build); return 2
        top['before_arm'] = read_m64(con)
        armed = True
        if RES[a.res] is not None:
            res_orig = {sym: rig.u8(sym) for sym in RES_SYMS}; top['res_orig'] = res_orig
            for sym in RES_SYMS: rig.poke(sym, '%02x' % RES[a.res])
        top['res'] = a.res; top['armed_saved'] = arm(rig, a, True)
        con.relaunch(a.build)
        top['boot'] = read_m64(con); print('boot', top['boot'], flush=True)
        if top['boot'].get('state') != 1:
            print('the wall did not come up: %s' % top['boot'].get('state_name')); rc = 2; return rc
        ga = argparse.Namespace(build=a.build, route=a.route, seconds=a.seconds, phases=a.phases, max_loads=GA.__dict__.get('DEFAULT_MAX_LOADS', 32), shots=False)
        try:
            from sweep_console import DEFAULT_MAX_LOADS; ga.max_loads = DEFAULT_MAX_LOADS
        except Exception: pass
        for scene in [x.strip() for x in a.scenes.split(',') if x.strip()]:
            r = top['scenes'][scene] = {}
            sd = os.path.join(out_dir, scene); os.makedirs(sd, exist_ok=True)
            try:
                r['m64_before'] = read_m64(con); r['flags_before'] = read_flags(con, hw)
                res = GA.run(rig, ga, scene, th, sd, log=lambda s: print(s, flush=True))
                GA.score(res, th); r['geaa_pass'] = bool(res.get('pass')); r['geaa'] = {'checks': res.get('checks'), 'aborted': res.get('aborted')}
                r['m64_after'] = read_m64(con); r['flags_after'] = read_flags(con, hw)
                if res.get('aborted'): r['error'] = 'acceptance aborted (console down?)'; break
            except Exception as e:
                r['error'] = '%s: %s' % (type(e).__name__, e); print('scene %s: %s' % (scene, r['error']), flush=True)
                if 'Down' in type(e).__name__: rc = 3; break
        txt = verdict(top); print(txt, end='', flush=True)
        if rc != 3: rc = 0 if top['pass'] else 1
    finally:
        if armed:
            try:
                for sym, v in (res_orig or {}).items(): rig.poke(sym, '%02x' % v)
                top['disarm_saved'] = arm(rig, a, False)
                if not a.keep: con.relaunch(a.build); top['after_boot'] = read_m64(con)
            except Exception as e:
                top['disarm_error'] = '%s: %s' % (type(e).__name__, e)
                print('DISARM FAILED (%s): console-up, then poke m64_req 00000000 + g_ini_dirty 01000000' % top['disarm_error'], flush=True)
                rc = 3 if rc in (0, 1) else rc
        GA.jdump(top, os.path.join(out_dir, 'result.json'), indent=1, default=str)
        with open(os.path.join(out_dir, 'summary.txt'), 'w') as f: f.write(verdict(top))
        print('out', out_dir, flush=True)
        try: hw.OWNER, hw.TOKEN = 'pm', t; print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
    return rc


if __name__ == '__main__':
    sys.exit(main())
