#!/usr/bin/env python3
"""psub_job.py BUILD [--stage smoke|run|scan] [--scenes beach] [--runs stock,split,splitj] - #264 / #268: the stock biped update vs the same update as two
half steps (psub_on 0 / 1 / 2), over ONE synthetic tl_xin recording, on a saved scene or a fresh map. The symbols it pokes and peeks (psub_cmd, psub_on, psub_lim,
psub_clr, psub_state, psub_tn, psub_cnt, psub_sum, psub_buf) are those of src/dev/psub.c (#268; the #264 asm at tag evidence/264-psub-asm had psub_on / psub_tn /
psub_buf only). A hw-bridge job (hw_cmds_job's lease rig).
  stage smoke: ensure_build, arm (psub_cmd 1), check psub_state and the 12 patched sites, disarm (psub_cmd 2), check every site is stock again. No recording.
  stage run:   arm; per scene the first run is scene-prepare, later ones a core-load of the same slot; per mode: pause, poke psub_on / psub_lim = 390 / psub_clr = 1,
               play the recording, resume, wait for the end, pause, peek psub_buf (hist 3 x 1024 u32, then 1024 trace records of 32 B) and the counters; disarm at the end.
               Raw dumps -> telemetry/psub/<tag>_<scene>_<mode>.bin (+ .json); tools/measure/psub_read.py prints the summary.
  stage scan:  scene-prepare the scene, list the machine / scenery-like objects (type 7 = device machine ...) with position and tag name (to find an elevator).
The recording (30 Hz game ticks, start = the tick the playback starts):
  0-29 neutral | 30-149 stick forward | 150-152 A (jump while running) | 153-209 forward | 210-239 neutral | 240-242 A (standing jump) |
  243-299 neutral | 300-359 stick right (strafe) | 360-389 neutral.   Scenes `map:NAME` = a fresh map via to_game via=pc.
Usage:  python3 tools/measure/psub_job.py BUILD --stage run --scenes beach,b30_battle [--runs stock,split,splitj] [--budget 900]"""
import argparse, json, os, struct, subprocess, sys, time
MOD = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(MOD, 'tools'))
import hw

REC_NAME = 'psub264.inp'
TICKS = 390
SEGS = [(0, 30, 0, 0, 0), (30, 150, 0, 32767, 0), (150, 153, 0, 32767, 255), (153, 210, 0, 32767, 0), (210, 240, 0, 0, 0), (240, 243, 0, 0, 255),
        (243, 300, 0, 0, 0), (300, 360, 32767, 0, 0), (360, 390, 0, 0, 0)]
HB, TRN = 1024, 1024                                     # psub.c PS_HB, PS_TRN
BLK = 3 * HB * 4 + TRN * 32
# the 12 patched sites (psub.c ps_patches): (VA, stock u32, symbol of the patched value; call sites: the stub symbol and the call's address)
CALLS = [(0x4CBA4, 0x4B9D0, 'psub_call'), (0x4C4AB, 0x49600, 'psub_phys'), (0x4C6F5, 0x4B330, 'psub_cnt1'), (0x4C8C2, 0x4B720, 'psub_cnt2'), (0x4BF72, 0x40880, 'psub_anim')]
OPS = [(0x49C8F, 0x1F0D04, 'psub_k_stick'), (0x49C9C, 0x1F0D04, 'psub_k_stick'), (0x49CB5, 0x1F0D04, 'psub_k_stick'), (0x49CF4, 0x1FB648, 'psub_k_g'),
       (0x4A117, 0x1F1050, 'psub_k_step'), (0x4A1DE, 0x1F1034, 'psub_k_fneg'), (0x4A1EB, 0x1F0AAC, 'psub_k_fpos')]


def recording():
    """HREC file: 64-byte header + one 24-byte sample {u32 tick, u16 sub, XINPUT_GAMEPAD} per tick (telem.c tl_smp / tl_rechdr)"""
    hdr = struct.pack('<6I32s2I', 0x43455248, 1, TICKS, 24, 0, 0, b'psub264 walk jump strafe', 0, 0)
    out = [hdr]
    for t in range(TICKS):
        lx, ly, a = next((s[2], s[3], s[4]) for s in SEGS if s[0] <= t < s[1])
        analog = bytes([a]) + bytes(7)
        out.append(struct.pack('<IH', t, 0) + struct.pack('<H8s4h', 0, analog, lx, ly, 0, 0))
    return b''.join(out)


def cli(*a):
    """a hw.py subcommand under the job's lease (env set by main); prints its output; returns rc"""
    print('>>', ' '.join(a), flush=True)
    rc = subprocess.call([sys.executable, os.path.join(MOD, 'tools', 'hw.py')] + list(a), cwd=MOD, env=os.environ, stdout=sys.stdout, stderr=subprocess.STDOUT, creationflags=hw.DS.win_flags())
    print('<< rc', rc, flush=True)
    return rc


def u32(sym, n=4):
    a, _ = hw._resolve(sym)
    return hw._peek(a, n)


def sym32(sym): return struct.unpack('<I', u32(sym))[0]


def cmd_poke(sym, val):
    """a command poke the game consumes: no read-back verification (a lost reply is judged by the peek that follows)"""
    try: hw.poke(hw._resolve(sym)[0], struct.pack('<I', val).hex(), verify=False)
    except Exception as e: print('poke %s: %s' % (sym, e), flush=True)


def sites(armed):
    """the 12 patched dwords: [(va, have, want_stock, want_patched)] read by peek"""
    out = []
    for va, to, stub in CALLS:
        out.append((va + 1, (to - (va + 5)) & 0xFFFFFFFF, (hw._resolve(stub)[0] - (va + 5)) & 0xFFFFFFFF))
    for va, old, var in OPS: out.append((va, old, hw._resolve(var)[0]))
    return [(a, struct.unpack('<I', hw._peek(a, 4))[0], s, p) for a, s, p in out]


def check_sites(armed):
    ok = True
    for a, have, s, p in sites(armed):
        want = p if armed else s
        print('  site %06x have %08x stock %08x patched %08x %s' % (a, have, s & 0xFFFFFFFF, p & 0xFFFFFFFF, 'ok' if have == want else 'MISMATCH'), flush=True)
        ok &= have == want
    return ok


def arm(on):
    cmd_poke('psub_cmd', 1 if on else 2); time.sleep(2.5)
    st = sym32('psub_state'); print('psub_state %#x (want %d)' % (st, 1 if on else 0), flush=True)
    return st == (1 if on else 0) and check_sites(on)


def run_one(tag, scene, mode, out_dir, budget_end, first):
    if time.time() > budget_end: raise RuntimeError('budget: no run starts after the job budget')
    t0 = time.time()
    if scene.startswith('map:'):
        if cli('to_game', 'map=' + scene[4:], 'fresh=true'): raise RuntimeError('to_game failed')
    elif first:
        if cli('scene-prepare', scene): raise RuntimeError('scene-prepare failed')
    else:
        if cli('core-load'): raise RuntimeError('core-load failed')
    hw._vpad()
    cli('pause')                       # the trace must start with the playback: no ticks between the clear and the first sample
    on = {'split': 1, 'splitj': 2}.get(mode, 0)
    if cli('poke', 'addr=psub_on', 'hex=%02x' % on): raise RuntimeError('poke psub_on failed')
    cmd_poke('psub_lim', TICKS); cmd_poke('psub_clr', 1)
    hw.agent('play', 10, on=False)
    r = hw.agent('play', 10, file=REC_NAME) or hw.status().get('pong') or {}
    if not r.get('play_on') and not r.get('play_n'):
        raise RuntimeError('playback did not start: %s' % {k: r.get(k) for k in ('play_on', 'play_n', 'play_idx')})
    if cli('resume'): raise RuntimeError('resume failed')
    end = time.time() + TICKS / 30.0 + 25
    time.sleep(max(0.0, TICKS / 30.0 - 1.5))
    while time.time() < end and (hw.status().get('pong') or {}).get('play_on'): time.sleep(0.1)
    cli('pause')
    base = sym32('psub_buf')
    meta = u32('psub_tn', 40)                                   # psub_tn, psub_t0g, psub_narm .. see below: read the counters separately
    cnt = struct.unpack('<3I', u32('psub_cnt', 12)); sm = struct.unpack('<3Q', u32('psub_sum', 24))
    tn = struct.unpack_from('<I', meta, 0)[0]
    blk = hw._peek(base, BLK) if base else b''
    p = hw.status().get('pong') or {}
    os.makedirs(out_dir, exist_ok=True)
    name = '%s_%s_%s' % (tag, scene.replace(':', '-'), mode)
    open(os.path.join(out_dir, name + '.bin'), 'wb').write(blk)
    info = dict(tag=tag, scene=scene, mode=mode, buf=hex(base), tn=tn, nj_jv_nc=[sym32('psub_nj'), sym32('psub_jv'), sym32('psub_nc')], cnt=list(cnt), sum=list(sm), state=sym32('psub_state'), slow_pm=p.get('slow_pm'),
                tsc_per_us=p.get('tsc_per_us'), map=p.get('map'), play_on=p.get('play_on'), seconds=round(time.time() - t0, 1))
    open(os.path.join(out_dir, name + '.json'), 'w').write(json.dumps(info))
    print('RESULT', json.dumps(info), flush=True)
    return info


def scan(scene):
    """list device machines (object type 7) of the scene's map: position and tag name"""
    if scene and cli('scene-prepare', scene): raise RuntimeError('scene-prepare failed')
    t = hw._u32(hw.OBJECTS); hd = hw._peek(t + 0x20, 0x18); mx = struct.unpack_from('<h', hd, 0)[0]; data = struct.unpack_from('<I', hd, 0x14)[0]
    tab = hw._peek(data, mx * 12); ta = hw._u32(0x39CE24); rows = []
    for i in range(mx):
        e = tab[i * 12:i * 12 + 12]
        if e[3] not in (6, 7, 8): continue                                   # scenery, machine, control
        o = struct.unpack_from('<I', e, 8)[0]
        ob = hw._peek(o, 0x20); tg = struct.unpack_from('<H', ob, 0)[0]
        ent = hw._peek(ta + tg * 32, 32); np_ = struct.unpack_from('<I', ent, 0x10)[0]
        try: nm = hw._peek(np_, 64).split(b'\0')[0].decode('latin1')
        except Exception: nm = '?'
        rows.append((hw.OBJ_TYPES.get(e[3], {7: 'machine', 8: 'control'}.get(e[3], e[3])), i, [round(x, 3) for x in struct.unpack_from('<3f', ob, 0xC)], nm))
    for r in rows: print('OBJ', json.dumps(r), flush=True)
    print('player', json.dumps(hw._player(cam=False).get('pos')), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build'); ap.add_argument('--stage', default='run'); ap.add_argument('--scenes', default='beach'); ap.add_argument('--runs', default='stock,split,splitj')
    ap.add_argument('--budget', type=float, default=900.0); ap.add_argument('--no-deploy', action='store_true'); ap.add_argument('--restore', default=''); ap.add_argument('--scan', action='store_true')
    a = ap.parse_args()
    start = time.time(); budget_end = start + a.budget
    tok = hw.acquire('pm', task='psub268', ttl=1800); t = tok['token'] if isinstance(tok, dict) else hw.TOKEN
    print('lease {"token": "%s"}' % t, flush=True)
    os.environ.update(HW_OWNER='pm', HW_TOKEN=t, HW_JOB='1'); hw.OWNER, hw.TOKEN = 'pm', t
    rc = 1; armed = False
    try:
        if cli('ensure_build', a.build): raise RuntimeError('ensure_build failed')
        if a.stage == 'smoke':
            print('psub_state before', hex(sym32('psub_state')), flush=True)
            if not check_sites(False): raise RuntimeError('stock sites differ before arming: nothing armed')
            armed = True
            if not arm(True): raise RuntimeError('arm failed')
            if not arm(False): raise RuntimeError('disarm failed')
            armed = False; print('SMOKE PASS', flush=True)
        elif a.stage == 'scan':
            scan(a.scenes.split(',')[0])
        else:
            print('psub_state before', hex(sym32('psub_state')), flush=True)          # staged: the install / restore check first, no recording yet
            if not check_sites(False): raise RuntimeError('stock sites differ before arming: nothing armed')
            armed = True
            if not arm(True): raise RuntimeError('arm failed')
            if not arm(False): raise RuntimeError('disarm failed')
            armed = False; print('SMOKE PASS (install + restore)', flush=True)
            rel, here = hw._local('mod/telemetry/' + REC_NAME)
            os.makedirs(os.path.dirname(here), exist_ok=True)
            open(here, 'wb').write(recording())
            hw.agent('upload', 20, local=rel, name=REC_NAME)
            out_dir = os.path.join(hw.data_dir(), 'telemetry', 'psub')
            for spec in a.scenes.split(','):                       # scene[:mode+mode]: per-scene modes, else --runs
                scene, _, ms = spec.partition(':') if not spec.startswith('map:') else (spec, '', '')
                for k, mode in enumerate(ms.split('+') if ms else a.runs.split(',')):
                    if k == 0 and not scene.startswith('map:'):
                        if cli('scene-prepare', scene): raise RuntimeError('scene-prepare failed')
                    if not armed:
                        armed = True
                        if not arm(True): raise RuntimeError('arm failed (psub_state %#x)' % sym32('psub_state'))
                    run_one(a.build, scene, mode, out_dir, budget_end, False)
            if a.scan: scan(None)
        rc = 0
    except Exception as e:
        print('FAILED', type(e).__name__, e, flush=True)
    finally:
        try: cmd_poke('psub_cmd', 2); time.sleep(2.5); print('final psub_state', hex(sym32('psub_state')), flush=True)
        except Exception as e: print('disarm failed', e, flush=True)
        try: cli('poke', 'addr=psub_on', 'hex=00')
        except Exception as e: print('psub_on reset failed', e, flush=True)
        try: hw.agent('play', 10, on=False)
        except Exception as e: print('play off failed', e, flush=True)
        if a.restore:
            try: cli('ensure_build', a.restore)
            except Exception as e: print('restore failed', e, flush=True)
        try: print('release', hw.release('pm', t), flush=True)
        except Exception as e: print('release failed', e, flush=True)
        print('job seconds', round(time.time() - start, 1), flush=True)
    sys.exit(rc)


if __name__ == '__main__': main()
